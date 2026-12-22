"""The Radar's first read: same rules as a draft, one cacheable prompt, every call costed."""
import json
from types import SimpleNamespace

import pytest

from aligncv import tailor as T
from aligncv.render import load_bank

BANK = load_bank()


@pytest.fixture(autouse=True)
def _usage_log_to_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(T, "USAGE_LOG", tmp_path / "usage.jsonl")


def test_a_draft_and_a_first_read_judge_requirements_by_the_same_words():
    """Two copies of the rules would drift, and the Radar would disagree with the draft for no
    reason anyone could see. One constant, in both prompts."""
    assert T.REQUIREMENT_RULES in T._system(BANK, "")
    system = T._assess_system(BANK)
    assert T.REQUIREMENT_RULES in system
    for rule in BANK.get("never_claim") or []:
        assert rule in system                    # a correction is never evidence for anything
    assert "# CONTENT BANK" in system and "never_claim:" not in system


def test_the_first_read_prompt_is_the_same_for_every_posting():
    """The posting goes in the user turn, so the provider caches the long part of every read."""
    assert T._assess_system(BANK) == T._assess_system(load_bank())
    assert "JOB DESCRIPTION" not in T._assess_system(BANK)


def fake_openai(monkeypatch, cached=4288):
    import openai
    seen = {}

    def parse(**kwargs):
        seen.update(kwargs)
        usage = SimpleNamespace(prompt_tokens=5000, completion_tokens=800,
                                prompt_tokens_details=SimpleNamespace(cached_tokens=cached))
        parsed = T.Assessment(summary="Backend, Go", pay="", requirements=[
            T.Requirement(text="Go", hard=True, met="met", evidence="Orbita", checkable=True)])
        return SimpleNamespace(usage=usage, choices=[SimpleNamespace(message=SimpleNamespace(parsed=parsed))])

    client = SimpleNamespace(beta=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(parse=parse))))
    monkeypatch.setattr(openai, "OpenAI", lambda **kw: client)
    return seen


def test_an_openai_cache_hit_is_logged_at_the_cached_price(monkeypatch):
    """OpenAI reports its own prefix-cache hits. Unread, every read was billed as if it missed."""
    seen = fake_openai(monkeypatch)
    out = T.assess("We need Go.", bank=BANK, provider="openai")
    assert out.requirements[0].met == "met"
    assert seen["model"] == T.OPENAI_MODEL and seen["reasoning_effort"] == T.EFFORT
    assert seen["messages"][1]["content"].startswith("# JOB DESCRIPTION\n\nWe need Go.")

    row = json.loads(T.USAGE_LOG.read_text(encoding="utf-8").strip())
    assert row["call"] == "assess" and row["cached_in"] == 4288
    inp, out_ = T.PRICES[T.OPENAI_MODEL]
    assert row["usd"] == pytest.approx((712 * inp + 4288 * inp * 0.1 + 800 * out_) / 1e6, abs=1e-6)


def test_one_client_per_provider_with_a_bounded_wait(monkeypatch):
    """The SDK default is a 600 s read timeout and two retries: a hung call held a worker for
    half an hour, and built a new client every time."""
    import anthropic
    import openai
    made = []
    for mod, name in ((openai, "OpenAI"), (anthropic, "Anthropic")):
        monkeypatch.setattr(mod, name, lambda **kw: made.append(kw) or object())
    assert T._client("openai") is T._client("openai")
    T._client("anthropic")
    assert made == [{"timeout": 120, "max_retries": 1}] * 2


def fake_openai_failing(monkeypatch, *, parse_exc=None, message=None, stream_usage=None):
    """A client whose call is billed and then fails, the three ways it does."""
    import openai
    usage = SimpleNamespace(prompt_tokens=5000, completion_tokens=900,
                            prompt_tokens_details=SimpleNamespace(cached_tokens=0))

    def parse(**kwargs):
        if parse_exc:
            raise parse_exc(usage)
        return SimpleNamespace(usage=usage, choices=[SimpleNamespace(message=message)])

    class Stream:
        current_completion_snapshot = SimpleNamespace(usage=stream_usage and usage)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def __iter__(self):
            return iter(())

        def get_final_completion(self):
            raise ValueError("does not fit the schema")

    completions = SimpleNamespace(parse=parse, stream=lambda **kw: Stream())
    client = SimpleNamespace(beta=SimpleNamespace(chat=SimpleNamespace(completions=completions)))
    monkeypatch.setattr(openai, "OpenAI", lambda **kw: client)


def failed_rows():
    return [json.loads(line) for line in T.USAGE_LOG.read_text(encoding="utf-8").splitlines()]


def test_a_call_that_hits_the_length_limit_is_still_billed_in_the_log(monkeypatch):
    """The provider charges for the tokens it spent before it ran out. Logged only on success,
    usage.jsonl undercounted exactly the calls that wasted the most."""
    from openai import LengthFinishReasonError
    fake_openai_failing(monkeypatch, parse_exc=lambda u: LengthFinishReasonError(
        completion=SimpleNamespace(usage=u)))
    with pytest.raises(LengthFinishReasonError):
        T.call("sys", [], T.Assessment, "openai", kind="tailor")
    (row,) = failed_rows()
    assert row["failed"] == "LengthFinishReasonError" and row["out"] == 900 and row["usd"] > 0


def test_a_streamed_answer_that_does_not_fit_the_schema_is_billed_in_the_log(monkeypatch):
    fake_openai_failing(monkeypatch, stream_usage=True)
    with pytest.raises(ValueError):
        T.call("sys", [], T.Assessment, "openai", kind="refine", on_delta=lambda t: None)
    (row,) = failed_rows()
    assert row["call"] == "refine" and row["failed"] == "ValueError" and row["in"] == 5000


def test_a_failure_with_no_reported_usage_logs_nothing_and_still_raises(monkeypatch):
    fake_openai_failing(monkeypatch)
    with pytest.raises(ValueError):
        T.call("sys", [], T.Assessment, "openai", kind="refine", on_delta=lambda t: None)
    assert not T.USAGE_LOG.exists()


def test_a_refusal_says_so_instead_of_returning_nothing(monkeypatch):
    """`parsed` is None on a refusal; the caller read a field off it and the user got a 502
    that said NoneType."""
    fake_openai_failing(monkeypatch, message=SimpleNamespace(parsed=None, refusal="I can't help with that."))
    with pytest.raises(RuntimeError, match="model refused: I can't help"):
        T.call("sys", [], T.Assessment, "openai", kind="tailor")
    (row,) = failed_rows()
    assert row["failed"] == "refusal"


def test_a_successful_row_has_no_failure_field(monkeypatch):
    fake_openai(monkeypatch)
    T.assess("We need Go.", bank=BANK, provider="openai")
    assert "failed" not in failed_rows()[0]


def test_a_retry_shares_its_kinds_cache_key(monkeypatch):
    """Requests with the same prefix only hit the same cache if the provider routes them
    to the same place; the key is how it is asked to."""
    seen = fake_openai(monkeypatch)
    T.call("sys", [], T.Assessment, "openai", kind="tailor-retry")
    assert seen["prompt_cache_key"] == "aligncv-tailor"
    T.call("sys", [], T.Assessment, "openai", kind="assess")
    assert seen["prompt_cache_key"] == "aligncv-assess"
    assert "prompt_cache_retention" not in seen


def test_the_cheap_model_reads_only_when_asked_to(monkeypatch):
    seen = fake_openai(monkeypatch, cached=0)
    monkeypatch.setattr(T, "ASSESS_MODEL", "fast")
    T.assess("We need Go.", bank=BANK, provider="openai")
    assert seen["model"] == T.FAST_OPENAI_MODEL and seen["reasoning_effort"] == "minimal"


def test_every_prompt_speaks_of_whoever_owns_the_bank():
    """The README says to replace content.yaml with your own, and the prompts went on saying Deniz."""
    assert T.for_owner(T._system(BANK, ""), BANK) == T._system(BANK, "")        # his bank: unchanged
    ada = {**BANK, "profile": {**BANK["profile"], "name": "Ada Lovelace"}}
    for text in (T._system(ada, "notes"), T._assess_system(ada), T._prep_system(ada, "notes"),
                 T.for_owner(T._user("jd", {}, "make it shorter", None), ada),
                 T.for_owner(T.DRAFT_RULES, ada), T.for_owner(T.COVER_LETTER_RULES, ada)):
        assert "Deniz" not in text and "DENIZ" not in text
    assert "You tailor Ada Lovelace's one-page resume" in T._system(ada, "")
    assert "# ADA ASKS" in T.for_owner(T._user("jd", {}, "make it shorter", None), ada)
