"""The cover letter with the model stubbed: saved, editable, revisable, and checked against the bank."""
import pytest
from fastapi.testclient import TestClient

from aligncv import app as A
from aligncv import tailor as T
from tests.test_app import BANK, _small, _tailored

# Small and fixed, so what counts as backed does not move when the real bank grows.
TINY = {
    "profile": {"name": "Ada Lovelace", "location": "London, UK"},
    "experience": [{"id": "acme", "role": "Data Engineer", "org": "Acme Analytics",
                    "tech": ["Python", "PostgreSQL"],
                    "bullets": [{"id": "acme.0", "text": "Cut report time from 40 to 12 minutes "
                                                         "with a PostgreSQL index."}]}],
    "projects": [{"id": "orbit", "name": "Orbit", "tech": ["PyTorch", "C++"],
                  "bullets": [{"id": "orbit.0", "text": "Trained a PyTorch model on 3,000 images."}]}],
    "skills": {"Languages": ["Python", "C++"]},
    "never_claim": ["Never state the 250k-user figure from Acme."],
}
POSTING = ("Comet Games makes Star Garden. Your work will reach millions.\n"
           "Requirements: 3+ years with Kotlin. Experience with Python.")
WATCH = "3+ years with Kotlin\nExperience with Python"
HONEST = ("Hello,\n\nAt Acme Analytics I cut report time from 40 to 12 minutes with a Postgres "
          "index. On Orbit I trained a PyTorch model on 3000 images in C++ and Python.\n\n"
          "Your games are played by millions, and I would like to do that kind of work at "
          "Comet Games as a Backend Engineer. Star Garden is why I noticed you.\n\nAda")


def check(text):
    return T.check_letter(text, TINY, posting=POSTING, watch=WATCH, company="Comet Games",
                          role="Backend Engineer")


@pytest.fixture(autouse=True)
def _usage_log_to_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(T, "USAGE_LOG", tmp_path / "usage.jsonl")


def test_a_letter_built_from_the_bank_raises_nothing():
    # Postgres for PostgreSQL, 3000 for 3,000, the company's own name and product, a sentence
    # opened with "Your": all honest, and a false alarm here is a warning nobody reads twice.
    assert check(HONEST) == []


def test_every_kind_of_invention_is_flagged_with_where_it_is():
    flags = check(HONEST + "\n\nI spent 2 years at Google writing Kotlin and TensorFlow, "
                           "and cut costs by 47% for 250k users.")
    by_text = {f["text"]: f for f in flags}
    assert by_text["Google"]["kind"] == "employer"
    assert by_text["Kotlin"]["kind"] == "tool"            # the posting asks for it, the bank lacks it
    assert by_text["TensorFlow"]["kind"] == "tool"        # spelled like a product, in no list at all
    assert by_text["47"]["kind"] == "number" and "cut costs by 47%" in by_text["47"]["context"]
    # NEVER CLAIM names 250k, but only to forbid it: that is not the bank backing it.
    assert by_text["250"]["kind"] == "number"
    assert [f["text"] for f in flags] == ["2", "Google", "Kotlin", "TensorFlow", "47", "250"]


def test_a_product_the_posting_names_outside_its_requirements_is_not_a_tool():
    assert check("Star Garden taught me a lot about pacing.") == []
    # With no requirement list to go on, the whole posting is watched instead.
    assert [f["text"] for f in T.check_letter("I know Star Garden.", TINY, posting=POSTING)] == ["Star", "Garden"]


def test_the_resume_wording_counts_as_backed():
    # The letter is written from the resume, which already passed the source validator.
    sel = {"projects": [{"id": "orbit", "bullets": [{"text": "Kept GC spikes off the frame.",
                                                     "sources": ["orbit.0"]}]}]}
    assert [f["text"] for f in check("Pooling kept GC spikes away.")] == ["GC"]
    assert T.check_letter("Pooling kept GC spikes away.", TINY, selection=sel) == []


def test_the_prompt_names_the_owner_and_never_he(monkeypatch):
    seen = []
    monkeypatch.setattr(T, "call", lambda system, messages, *a, **k:
                        seen.append((system, messages[0]["content"])) or T.Letter(text=HONEST))
    T.cover_letter(POSTING, {}, bank=TINY, current="Old letter.", instruction="shorter",
                   watch=WATCH, company="Comet Games", role="Backend Engineer")
    system, user = seen[0]
    assert "Ada Lovelace" in system and "Deniz" not in system and "Deniz" not in user
    for word in (" he ", " him ", " his "):
        assert word not in T.COVER_LETTER_RULES.lower()
    assert "# CURRENT LETTER\n\nOld letter." in user and "# ADA ASKS\n\nshorter" in user


def test_a_fresh_letter_ignores_the_old_one(monkeypatch):
    seen = []
    monkeypatch.setattr(T, "call", lambda s, messages, *a, **k:
                        seen.append(messages[0]["content"]) or T.Letter(text=HONEST))
    T.cover_letter(POSTING, {}, bank=TINY, current="Old letter.")
    assert "Old letter." not in seen[0] and "ASKS" not in seen[0]


def test_an_invented_number_buys_one_retry_with_the_complaint(monkeypatch):
    calls = []

    def fake(system, messages, schema, *a, **k):
        calls.append((messages[0]["content"], k.get("kind")))
        return T.Letter(text=HONEST + " I cut costs by 47%." if len(calls) == 1 else HONEST)

    monkeypatch.setattr(T, "call", fake)
    text, flags = T.cover_letter(POSTING, {}, bank=TINY, watch=WATCH, company="Comet Games",
                                 role="Backend Engineer")
    assert text == HONEST and flags == []
    assert len(calls) == 2 and calls[1][1] == "cover-letter-retry"
    assert "thrown away" in calls[1][0] and "47" in calls[1][0]


def test_a_letter_flagged_twice_comes_back_with_its_flags_not_an_error(monkeypatch):
    calls = []
    monkeypatch.setattr(T, "call", lambda *a, **k: calls.append(1) or T.Letter(text="I cut it by 47%."))
    text, flags = T.cover_letter(POSTING, {}, bank=TINY)
    assert len(calls) == 2 and text == "I cut it by 47%." and flags[0]["text"] == "47"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(A, "APPS", tmp_path / "applications")
    return TestClient(A.app)


@pytest.fixture
def base(client, monkeypatch):
    monkeypatch.setattr(T, "tailor", lambda *a, **k: _tailored(_small(BANK)))
    b = client.post("/api/apps", json={"company": "Acme", "role": "Backend Engineer",
                                       "jd": "We need Go.", "url": ""}).json()
    return f"/api/apps/{b['company']}/{b['slug']}"


def test_the_letter_is_saved_and_comes_back_without_paying_again(client, base, monkeypatch):
    assert client.get(base).json()["letter"] is None
    seen = {}

    def fake(jd, selection, **k):
        seen.update(jd=jd, **k)
        return "Dear Acme,\n\nI built things.", []

    monkeypatch.setattr(T, "cover_letter", fake)
    letter = client.post(base + "/cover-letter", json={}).json()["letter"]
    assert letter["text"] == "Dear Acme,\n\nI built things." and letter["flags"] == [] and letter["made"]
    assert seen["jd"] == "We need Go." and seen["instruction"] is None
    assert seen["company"] == "Acme" and seen["role"] == "Backend Engineer"
    assert (A.APPS / base.split("/")[3] / base.split("/")[4] / "cover-letter.md").read_text() == letter["text"]

    monkeypatch.setattr(T, "cover_letter", lambda *a, **k: pytest.fail("reopening must not call the model"))
    assert client.get(base).json()["letter"]["text"] == letter["text"]


def test_a_hand_edit_is_saved_and_checked_like_a_generated_one(client, base):
    r = client.put(base + "/cover-letter", json={"text": "I cut latency by 947 ms at Orbita."})
    flags = r.json()["letter"]["flags"]
    assert [f["text"] for f in flags] == ["947"]           # Orbita is in the bank, 947 is not
    assert client.get(base).json()["letter"]["text"] == "I cut latency by 947 ms at Orbita."
    assert client.put(base + "/cover-letter", json={"text": "  "}).status_code == 400


def test_an_instruction_revises_the_letter_on_screen(client, base, monkeypatch):
    client.put(base + "/cover-letter", json={"text": "Saved letter."})
    seen = {}
    monkeypatch.setattr(T, "cover_letter", lambda jd, sel, **k: seen.update(k) or ("Kısa mektup.", []))
    out = client.post(base + "/cover-letter", json={"instruction": " in Turkish ", "text": "Unsaved edit."})
    assert out.json()["letter"]["text"] == "Kısa mektup."
    assert seen["instruction"] == "in Turkish" and seen["current"] == "Unsaved edit."

    client.post(base + "/cover-letter", json={"instruction": "shorter"})
    assert seen["current"] == "Kısa mektup."              # nothing on screen: the saved one


def test_a_model_failure_leaves_the_saved_letter_alone(client, base, monkeypatch):
    client.put(base + "/cover-letter", json={"text": "Keep me."})

    def boom(*a, **k):
        raise RuntimeError("overloaded")

    monkeypatch.setattr(T, "cover_letter", boom)
    assert client.post(base + "/cover-letter", json={"instruction": "shorter"}).status_code == 502
    assert client.get(base).json()["letter"]["text"] == "Keep me."
