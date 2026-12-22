"""Interview prep with the model stubbed: the resume's honesty rule, applied to what he will say."""
import pytest
from fastapi.testclient import TestClient

from aligncv import app as A
from aligncv import tailor as T
from aligncv.render import bullet_index, load_bank
from tests.test_app import BANK, _small, _tailored

POINTS = bullet_index(BANK)
FIRST = next(iter(POINTS))                 # a real point id, whatever the bank holds today
TEXT = POINTS[FIRST]


def q(points, sources, kind="resume", honest=""):
    return T.PrepQuestion(question="Walk me through it.", why="It leads the resume.", kind=kind,
                          points=points, sources=sources, honest=honest)


def prep(*questions):
    return T.Prep(questions=list(questions), ask_them=["How is the team split?"])


@pytest.fixture(autouse=True)
def _usage_log_to_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(T, "USAGE_LOG", tmp_path / "usage.jsonl")


def test_a_point_restating_its_source_passes():
    T.validate_prep(prep(q([TEXT], [FIRST])), BANK)


def test_an_unknown_source_is_refused():
    with pytest.raises(ValueError, match="unknown source"):
        T.validate_prep(prep(q(["Something"], ["nowhere.0"])), BANK)


def test_a_number_the_sources_never_state_is_refused():
    with pytest.raises(ValueError, match="947"):
        T.validate_prep(prep(q(["Cut it by 947 ms."], [FIRST])), BANK)


def test_a_tool_of_his_the_sources_never_name_is_refused():
    vocabulary = sorted(T.tech_vocabulary(BANK))
    owner = T.bullet_owner(BANK)[FIRST]
    stack = {t for s in ("experience", "projects") for i in BANK[s] if i["id"] == owner for t in i.get("tech") or []}
    foreign = next(t for t in vocabulary if t not in TEXT and t not in stack)
    with pytest.raises(ValueError, match=foreign.replace("+", r"\+")):
        T.validate_prep(prep(q([f"Built it with {foreign}."], [FIRST])), BANK)


def test_a_gap_with_nothing_near_it_may_cite_nothing():
    T.validate_prep(prep(q([], [], kind="gap", honest="Say you have not used it and what is closest.")), BANK)


def test_a_rejected_prep_buys_one_retry_with_the_complaint(monkeypatch):
    calls = []

    def fake(system, messages, schema, *a, **k):
        calls.append(messages[0]["content"])
        return prep(q(["Cut it by 947 ms."], [FIRST])) if len(calls) == 1 else prep(q([TEXT], [FIRST]))

    monkeypatch.setattr(T, "call", fake)
    out = T.prepare("We need Go.", {}, [], bank=BANK)
    assert len(calls) == 2 and "947" in calls[1] and "rejected" in calls[1]
    assert out.questions[0].points == [TEXT]

    monkeypatch.setattr(T, "call", lambda *a, **k: prep(q(["Cut it by 947 ms."], [FIRST])))
    with pytest.raises(ValueError):
        T.prepare("We need Go.", {}, [], bank=BANK)


def test_a_miscased_id_resolves_rather_than_costing_a_retry(monkeypatch):
    monkeypatch.setattr(T, "call", lambda *a, **k: prep(q([TEXT], [FIRST.upper()])))
    assert T.prepare("x", {}, [], bank=BANK).questions[0].sources == [FIRST]


def test_the_prompt_carries_the_never_claim_list_and_the_bank():
    system = T._prep_system(BANK, "They run Go.")
    for rule in BANK.get("never_claim") or []:
        assert rule in system
    assert "# CONTENT BANK" in system and "They run Go." in system


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(A, "APPS", tmp_path / "applications")
    return TestClient(A.app)


def test_prep_is_stored_beside_the_application_and_comes_back_with_it(client, monkeypatch):
    monkeypatch.setattr(T, "tailor", lambda *a, **k: _tailored(_small(BANK)))
    b = client.post("/api/apps", json={"company": "Acme", "role": "Backend Engineer", "jd": "We need Go.", "url": ""}).json()
    base = f"/api/apps/{b['company']}/{b['slug']}"
    assert client.get(base).json()["prep"] is None
    assert client.get(base + "/prep.md").status_code == 404

    seen = {}

    def fake_prepare(jd, selection, requirements, **k):
        seen.update(jd=jd, selection=selection)
        return prep(q([TEXT], [FIRST]), q([], [], kind="gap", honest="Name the nearest thing."))

    monkeypatch.setattr(T, "prepare", fake_prepare)
    r = client.post(base + "/prep").json()["prep"]
    assert seen["jd"] == "We need Go." and seen["selection"] == b["state"]["selection"]
    assert len(r["questions"]) == 2 and r["made"]
    assert client.get(base).json()["prep"]["questions"][0]["sources"] == [FIRST]

    page = client.get(base + "/prep.md")
    assert page.status_code == 200
    md = page.text
    assert md.startswith("# Backend Engineer at Acme: interview prep")
    assert "From " in md and FIRST not in md           # sources read as "Orbita 2", not ids
    assert "**If they press:** Name the nearest thing." in md and "## Ask them" in md


def test_a_prep_that_fails_twice_is_explained(client, monkeypatch):
    monkeypatch.setattr(T, "tailor", lambda *a, **k: _tailored(_small(BANK)))
    b = client.post("/api/apps", json={"company": "Acme", "role": "Eng", "jd": "x", "url": ""}).json()

    def bad(*a, **k):
        raise ValueError("'Walk me' cites unknown source 'x.1'")

    monkeypatch.setattr(T, "prepare", bad)
    r = client.post(f"/api/apps/{b['company']}/{b['slug']}/prep")
    assert r.status_code == 502 and "not in your content" in r.json()["detail"]
