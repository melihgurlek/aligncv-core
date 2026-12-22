"""App-layer behaviour with the model stubbed: the store, the one-page guard, the PUT gate."""
import json
import urllib.parse

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from aligncv import app as A
from aligncv import tailor as T
from aligncv.render import full_selection, load_bank

BANK = load_bank()


def _tailored(sel_dict, reply="ok", note="", reserve=()):
    """Build a real Tailored object from a plain selection dict."""
    sel = dict(sel_dict)
    sel["skills"] = [{"group": g, "items": i} for g, i in sel["skills"].items()]
    return T.Tailored(selection=T.Selection(**sel), reply=reply,
                      reserve=[T.ReserveItem(**r) for r in reserve],
                      reasons=[T.Reason(title="Orbita leads", detail="It is the only Go experience.")],
                      gaps=T.Gaps(requirements=[], keywords_absent=[]), company_note=note)


def _small(bank):
    """A plausible one-page selection: one job, one project."""
    full = full_selection(bank)
    return {"education": ["ait"], "experience": [{**e, "bullets": e["bullets"][:4]} for e in full["experience"][:1]],
            "projects": [{**full["projects"][0], "bullets": full["projects"][0]["bullets"][:2]}],
            "skills": {"Languages": bank["skills"]["Languages"]}}


def _mid(bank):
    """Between _small and the whole bank: fills the page without spilling off it."""
    full = full_selection(bank)
    return {"education": full["education"],
            "experience": [{**e, "bullets": e["bullets"][:3]} for e in full["experience"][:2]],
            "projects": [{**p, "bullets": p["bullets"][:2]} for p in full["projects"][:2]],
            "skills": bank["skills"]}


@pytest.fixture(autouse=True)
def _usage_log_to_tmp(tmp_path, monkeypatch):
    """Never let a test run append to the repo's real usage log."""
    monkeypatch.setattr(T, "USAGE_LOG", tmp_path / "usage.jsonl")


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(A, "APPS", tmp_path / "applications")
    return TestClient(A.app)


def test_create_renders_and_files_by_company(client, monkeypatch):
    monkeypatch.setattr(T, "tailor", lambda *a, **k: _tailored(_small(BANK), note="Go shop."))
    r = client.post("/api/apps", json={"company": "Orbita", "role": "Backend Engineer",
                                       "jd": "We need Go and Redis.", "url": ""})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["company"] == "orbita" and body["state"]["pages"] == 1

    d = A.APPS / "orbita" / body["slug"]
    assert (d / "resume.pdf").exists() and (d / "job.md").exists()
    # the model's durable note lands in the company file, dated
    assert "Go shop." in (A.APPS / "orbita" / "company.md").read_text()
    assert client.get("/api/tree").json()[0]["company"] == "orbita"


def test_overflow_buys_a_trim_and_a_trim_that_lands_buys_nothing_more(client, monkeypatch):
    calls = []

    def fake(*a, **k):
        calls.append(k.get("note"))
        # first call returns the whole bank (2 pages), the retry returns a full one-pager
        return _tailored(_mid(BANK) if k.get("note") else full_selection(BANK))

    monkeypatch.setattr(T, "tailor", fake)
    state = client.post("/api/apps", json={"company": "Acme", "role": "Eng",
                                           "jd": "x", "url": ""}).json()["state"]
    assert state["pages"] == 1
    assert len(calls) == 2 and "must be exactly one" in calls[1]
    assert "auto-trimmed" in state["messages"][-1]["content"]


def test_put_rejects_a_bullet_that_cites_nothing_real(client, monkeypatch):
    monkeypatch.setattr(T, "tailor", lambda *a, **k: _tailored(_small(BANK)))
    b = client.post("/api/apps", json={"company": "Acme", "role": "Eng", "jd": "x", "url": ""}).json()

    bad = json.loads(json.dumps(b["state"]["selection"]))
    bad["experience"][0]["bullets"][0] = {"text": "Led a team of 40.", "sources": ["lumen.99"]}
    r = client.put(f"/api/apps/{b['company']}/{b['slug']}", json={"selection": bad})
    assert r.status_code == 400 and "unknown source" in r.json()["detail"]

    # and the stored state is untouched
    kept = client.get(f"/api/apps/{b['company']}/{b['slug']}").json()["state"]
    assert kept["selection"] == b["state"]["selection"]


def test_deleting_an_application_takes_the_company_with_the_last_one(client, monkeypatch):
    monkeypatch.setattr(T, "tailor", lambda *a, **k: _tailored(_small(BANK)))
    one = client.post("/api/apps", json={"company": "Acme", "role": "Eng", "jd": "x", "url": ""}).json()
    two = client.post("/api/apps", json={"company": "Acme", "role": "Ops", "jd": "y", "url": ""}).json()

    r = client.delete(f"/api/apps/{one['company']}/{one['slug']}")
    assert r.status_code == 200 and r.json()["company_removed"] is False
    assert not (A.APPS / one["company"] / one["slug"]).exists()
    assert (A.APPS / two["company"] / two["slug"]).exists()          # its sibling is untouched
    assert client.get(f"/api/apps/{one['company']}/{one['slug']}").status_code == 404

    # the last one at a company takes the company folder, and the notes in it, with it
    (A.APPS / two["company"] / "company.md").write_text("They run Go.", encoding="utf-8")
    r = client.delete(f"/api/apps/{two['company']}/{two['slug']}")
    assert r.json()["company_removed"] is True
    assert not (A.APPS / two["company"]).exists()
    assert client.get("/api/tree").json() == []                      # no empty company left behind


def test_app_dir_cannot_escape_the_applications_folder(client, tmp_path):
    """DELETE hands this straight to rmtree, so it must refuse anything outside APPS.

    Tested on app_dir itself: routing normalises a traversing URL before it ever gets here,
    so going through the client would pass whether or not the check existed.
    """
    outside = tmp_path / "precious"
    outside.mkdir()
    (outside / "state.json").write_text("{}", encoding="utf-8")
    # The traversal has to be resolvable or the existing state.json check refuses it first
    # and the guard is never reached, which is exactly how an earlier version of this test
    # managed to pass with the guard deleted.
    (A.APPS / "acme").mkdir(parents=True)

    for name in ("../../precious", "../../precious/", "../.."):
        with pytest.raises(HTTPException) as e:
            A.app_dir("acme", name)
        assert e.value.status_code == 404
    assert outside.exists()


def test_status_update(client, monkeypatch):
    monkeypatch.setattr(T, "tailor", lambda *a, **k: _tailored(_small(BANK)))
    b = client.post("/api/apps", json={"company": "Acme", "role": "Eng", "jd": "x", "url": ""}).json()
    r = client.put(f"/api/apps/{b['company']}/{b['slug']}", json={"status": "applied"})
    assert r.json()["state"]["status"] == "applied"
    assert client.put(f"/api/apps/{b['company']}/{b['slug']}", json={"status": "nope"}).status_code == 400
    # each change is dated, and setting the same status again is not a change
    client.put(f"/api/apps/{b['company']}/{b['slug']}", json={"status": "applied"})
    st = client.put(f"/api/apps/{b['company']}/{b['slug']}", json={"status": "interviewing"}).json()["state"]
    assert [h["status"] for h in st["history"]] == ["applied", "interviewing"] and st["history"][0]["at"]


def test_bank_save_adds_a_project(client, monkeypatch, tmp_path):
    monkeypatch.setattr(A, "BANK_PATH", tmp_path / "content.yaml")
    bank = json.loads(json.dumps(BANK))
    bank["projects"].append({"id": "newthing", "name": "New Thing", "subtitle": "", "context": "Personal",
                             "tech": ["Python"], "link": "", "bullets": ["Built a new thing."]})
    r = client.put("/api/bank", json=bank)
    assert r.status_code == 200, r.text
    saved = A.yaml.safe_load((tmp_path / "content.yaml").read_text())
    assert saved["projects"][-1]["id"] == "newthing"
    assert "AlignCV content bank" in (tmp_path / "content.yaml").read_text()


def test_bank_save_refuses_to_orphan_a_cited_point(client, monkeypatch, tmp_path):
    monkeypatch.setattr(A, "BANK_PATH", tmp_path / "content.yaml")
    monkeypatch.setattr(T, "tailor", lambda *a, **k: _tailored(_small(BANK)))
    client.post("/api/apps", json={"company": "Acme", "role": "Eng", "jd": "x", "url": ""})

    bank = json.loads(json.dumps(BANK))
    bank["experience"][0]["bullets"] = bank["experience"][0]["bullets"][:1]   # drop points in use
    r = client.put("/api/bank", json=bank)
    assert r.status_code == 409
    assert "still needs" in r.json()["detail"]
    assert not (tmp_path / "content.yaml").exists()      # nothing written


def test_bank_save_rejects_an_item_with_no_points(client, monkeypatch, tmp_path):
    monkeypatch.setattr(A, "BANK_PATH", tmp_path / "content.yaml")
    bank = json.loads(json.dumps(BANK))
    bank["projects"].append({"id": "empty", "name": "Empty", "context": "", "tech": [], "bullets": []})
    assert client.put("/api/bank", json=bank).status_code == 400


def test_free_text_drafts_an_entry_without_saving(client, monkeypatch, tmp_path):
    monkeypatch.setattr(A, "BANK_PATH", tmp_path / "content.yaml")
    monkeypatch.setattr(T, "draft_bank_entry", lambda *a, **k: T.BankDraft(
        kind="project", id="nightlybatch", name="Nightly Batch", org="", subtitle="Export batcher",
        context="Personal", location="", dates="", link="github.com/denizornek/nb",
        tech=["Go"], bullets=["Built a Go CLI that batches nightly exports using worker pools."],
        missing=["When you built it."]))
    r = client.post("/api/bank/draft", json={"text": "built a go cli for nightly exports"})
    assert r.status_code == 200
    body = r.json()
    assert body["item"]["kind"] == "project" and body["item"]["id"] == "nightlybatch"
    assert body["missing"] == ["When you built it."]
    assert not (tmp_path / "content.yaml").exists()      # drafting writes nothing


def test_failed_creation_leaves_nothing_behind(client, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("Could not resolve authentication method. Expected the api_key to be set")
    monkeypatch.setattr(T, "tailor", boom)
    r = client.post("/api/apps", json={"company": "Probe Co", "role": "Eng", "jd": "x", "url": ""})
    assert r.status_code == 502
    assert f"{A.provider().upper()}_API_KEY" in r.json()["detail"]   # says what to actually do
    assert not (A.APPS / "probe-co").exists()             # no empty company in the sidebar
    assert client.get("/api/tree").json() == []


def test_pdf_downloads_under_a_sendable_name(client, monkeypatch):
    monkeypatch.setattr(T, "tailor", lambda *a, **k: _tailored(_small(BANK)))
    b = client.post("/api/apps", json={"company": "Orbita", "role": "Backend Engineer",
                                       "jd": "x", "url": ""}).json()
    r = client.get(f"/api/apps/{b['company']}/{b['slug']}/pdf?download=true")
    assert r.status_code == 200
    # Starlette percent-encodes a name with spaces into RFC 5987 filename*; what matters is
    # what the browser writes to disk, so assert that rather than the wire format.
    disposition = r.headers["content-disposition"]
    saved_as = urllib.parse.unquote(disposition.split("\'\'")[-1]) if "\'\'" in disposition \
        else disposition.split('filename="')[-1].rstrip('"')
    assert saved_as == "Deniz Ornek - Backend Engineer - Orbita.pdf"
    # the inline preview must NOT force a download
    assert "attachment" not in client.get(f"/api/apps/{b['company']}/{b['slug']}/pdf").headers.get("content-disposition", "")


def test_posting_read_prefills_company_and_role(client, monkeypatch):
    monkeypatch.setattr(T, "read_posting",
                        lambda *a, **k: T.Posting(company="Orbita", role="Backend Engineer", body_start="", body_end=""))
    r = client.post("/api/posting/read", json={"text": "Orbita is hiring a Backend Engineer…"})
    assert r.json() == {"company": "Orbita", "role": "Backend Engineer", "body": ""}


def test_posting_read_failure_is_explained_not_a_500(client, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("Expected the api_key to be set")
    monkeypatch.setattr(T, "read_posting", boom)
    r = client.post("/api/posting/read", json={"text": "x" * 200})
    assert r.status_code == 502 and f"{A.provider().upper()}_API_KEY" in r.json()["detail"]


def test_read_posting_uses_the_fast_model_without_thinking_or_effort(monkeypatch):
    import anthropic

    captured = {}

    class FakeMessages:
        def parse(self, **kwargs):
            captured.update(kwargs)
            resp = type("Resp", (), {})()
            resp.usage = type("U", (), {"input_tokens": 1200, "output_tokens": 40,
                                        "cache_read_input_tokens": 0})()
            resp.stop_reason = "end_turn"
            resp.parsed_output = T.Posting(company="Orbita", role="Backend Engineer", body_start="", body_end="")
            return resp

    class FakeClient:
        messages = FakeMessages()

    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: FakeClient())
    T.read_posting("Orbita is hiring a Backend Engineer…")
    assert captured["model"] == T.FAST_ANTHROPIC_MODEL == "claude-haiku-4-5"
    assert "thinking" not in captured
    assert "output_config" not in captured
    # Too short to reach Haiku's 4096-token cache minimum, so it is not marked.
    assert isinstance(captured["system"], str)   # unmarked: a plain string, not a cache block

    # The main path keeps thinking and marks the big system prefix for caching.
    captured.clear()
    T.call("RULES AND BANK", [{"role": "user", "content": "hi"}], T.Posting)
    assert captured["model"] == T.ANTHROPIC_MODEL
    assert captured["thinking"] == {"type": "adaptive"}
    assert captured["system"] == [
        {"type": "text", "text": "RULES AND BANK", "cache_control": {"type": "ephemeral"}}]


def test_voice_rules_reach_every_prompt_that_writes_prose(monkeypatch):
    import anthropic
    from aligncv.render import load_bank

    # Brace-safe, or RULES.format() below raises KeyError; dash-free, or the prompt
    # models the tell it bans.
    assert "{" not in T.VOICE and "}" not in T.VOICE
    assert "—" not in T.VOICE and "–" not in T.VOICE

    # tailor() and cover_letter() both compose from _system().
    assert T.VOICE in T._system(load_bank(), "They run Go.")

    # draft_bank_entry() builds its own system prompt and writes bullets too.
    captured = {}

    class FakeMessages:
        def parse(self, **kwargs):
            captured.update(kwargs)
            resp = type("Resp", (), {})()
            resp.usage = type("U", (), {"input_tokens": 1200, "output_tokens": 40,
                                        "cache_read_input_tokens": 0})()
            resp.stop_reason = "end_turn"
            resp.parsed_output = T.BankDraft(
                kind="project", id="x", name="X", org="", subtitle="", context="", location="",
                dates="", link="", tech=[], bullets=["Built a thing."], missing=[])
            return resp

    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: type("C", (), {"messages": FakeMessages()})())
    T.draft_bank_entry("built a thing")
    assert T.VOICE in captured["system"][0]["text"]


def test_rules_has_only_the_one_format_placeholder():
    """RULES.format(never_claim=...) runs over the whole prompt in _system(). A second stray
    `{` or `}` added later would raise KeyError/IndexError there, not silently pass through."""
    assert T.RULES.count("{") == 1 and T.RULES.count("}") == 1
    assert "{never_claim}" in T.RULES


def test_provider_switch_is_global_and_reaches_the_model(client, monkeypatch, tmp_path):
    """The switch is worth nothing if it does not actually change the call."""
    monkeypatch.setattr(A, "SETTINGS", tmp_path / "settings.json")
    seen = []
    monkeypatch.setattr(T, "tailor", lambda *a, **k: seen.append(k.get("provider")) or _tailored(_small(BANK)))

    assert client.get("/api/settings").json()["provider"] == T.PROVIDER   # .env is the default
    client.post("/api/apps", json={"company": "Acme", "role": "Eng", "jd": "x", "url": ""})
    assert seen[-1] == T.PROVIDER

    assert client.put("/api/settings", json={"provider": "openai"}).status_code == 200
    client.post("/api/apps", json={"company": "Beta", "role": "Eng", "jd": "x", "url": ""})
    assert seen[-1] == "openai"

    # survives a restart, and refuses a provider that does not exist
    assert A.provider() == "openai"
    assert client.put("/api/settings", json={"provider": "hunch"}).status_code == 400
    assert A.provider() == "openai"

    # switching keeps what else settings.json holds: the Radar's phone alert topic
    A.SETTINGS.write_text(json.dumps({"provider": "openai", "phone_alerts_topic": "deniz-x7"}))
    client.put("/api/settings", json={"provider": "anthropic"})
    assert json.loads(A.SETTINGS.read_text())["phone_alerts_topic"] == "deniz-x7"


def test_every_model_call_is_costed_in_the_usage_log(monkeypatch, tmp_path):
    """Without this the honest answer to "what did that cost" is a shrug."""
    import anthropic
    log = tmp_path / "usage.jsonl"
    monkeypatch.setattr(T, "USAGE_LOG", log)

    class FakeMessages:
        def parse(self, **kwargs):
            resp = type("Resp", (), {})()
            resp.usage = type("U", (), {"input_tokens": 4000, "output_tokens": 1000,
                                        "cache_read_input_tokens": 3000})()
            resp.stop_reason = "end_turn"
            resp.parsed_output = T.Posting(company="Peak", role="Backend Engineer", body_start="", body_end="")
            return resp

    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: type("C", (), {"messages": FakeMessages()})())
    monkeypatch.setattr(T, "PROVIDER", "anthropic")
    T.read_posting("Peak is hiring")

    row = json.loads(log.read_text(encoding="utf-8").strip())
    assert row["call"] == "read-posting" and row["model"] == T.FAST_ANTHROPIC_MODEL
    assert row["in"] == 4000 and row["out"] == 1000 and row["cached_in"] == 3000
    # 1000 uncached + 3000 cached at a tenth + 1000 out, at Haiku's $1/$5
    assert row["usd"] == pytest.approx(0.001 * 1 + 0.003 * 0.1 * 1 + 0.001 * 5, rel=1e-6)


POSTING = """Company logo for, Peak.
Reposted 1 week ago · Over 100 people clicked apply
Batıkan Soysal • Senior Data Scientist at Peak
About the job
We need a backend engineer.
Requirements: 3+ years of Go.
"""


def _fake_read(monkeypatch, start, end):
    import anthropic

    class FakeMessages:
        def parse(self, **kwargs):
            r = type("Resp", (), {})()
            r.usage = type("U", (), {"input_tokens": 900, "output_tokens": 20,
                                     "cache_read_input_tokens": 0})()
            r.stop_reason = "end_turn"
            r.parsed_output = T.Posting(company="Peak", role="Backend Engineer",
                                        body_start=start, body_end=end)
            return r

    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: type("C", (), {"messages": FakeMessages()})())
    monkeypatch.setattr(T, "PROVIDER", "anthropic")
    T._CLIENTS.clear()          # called several times per test, each with a different fake
    return T.read_posting(POSTING)


def test_the_trim_is_a_slice_of_the_paste_or_it_does_not_happen(monkeypatch):
    """Cutting between two verbatim markers means no requirement can be reworded in transit."""
    body = _fake_read(monkeypatch, "About the job", "Requirements: 3+ years of Go.").body
    assert body.startswith("About the job") and body.endswith("3+ years of Go.")
    assert "clicked apply" not in body and "Company logo" not in body
    assert "Batıkan Soysal" not in body          # a bystander, off to the model on every turn

    # a marker the model reworded cannot be found, so nothing is trimmed
    assert _fake_read(monkeypatch, "About the role", "Requirements: 3+ years of Go.").body == ""
    assert _fake_read(monkeypatch, "About the job", "Requirements: 2+ years of Go.").body == ""
    # markers the wrong way round, and an honest "I am not sure"
    assert _fake_read(monkeypatch, "Requirements: 3+ years of Go.", "About the job").body == ""
    assert _fake_read(monkeypatch, "", "").body == ""


def test_progress_reports_stages_and_keeps_ticking_through_silence(client):
    """The model writes nothing for most of a build, so silence has to look alive."""
    job = "test-job"
    A.open_progress(job)            # as the build does, before anyone subscribes
    A.emit(job, "Reading your content and the posting")
    A.emit(job, "Typesetting the PDF")
    A.emit(job, None)
    with client.stream("GET", f"/api/progress/{job}") as r:
        lines = [json.loads(l[6:]) for l in r.iter_lines() if l.startswith("data: ")]

    assert [d["text"] for d in lines[:2]] == ["Reading your content and the posting",
                                              "Typesetting the PDF"]
    assert all("secs" in d for d in lines)          # the clock the user watches during silence
    assert job not in A.PROGRESS                    # the queue is not left behind


def test_a_build_without_a_job_id_still_works(client, monkeypatch):
    """Progress is a side channel; nothing may depend on anyone listening."""
    monkeypatch.setattr(T, "tailor", lambda *a, **k: _tailored(_small(BANK)))
    r = client.post("/api/apps", json={"company": "Quiet Co", "role": "Eng", "jd": "x", "url": ""})
    assert r.status_code == 200 and r.json()["state"]["pages"] == 1
    A.emit(None, "into the void")                   # must not raise
    A.emit("nobody-is-listening", "nor this")


def test_the_download_name_comes_from_the_bank_not_a_hardcoded_one(tmp_path):
    """It said deniz-ornek for whoever ran it, which the README invites people to do."""
    bank = {"profile": {"name": "Ada Lovelace"}}
    assert A.download_name({"role": "Analyst", "company": "acme-co"}, bank) == \
        "Ada Lovelace - Analyst - Acme Co.pdf"

    # folded to ASCII for the header and for upload forms of unknown vintage
    assert A.download_name({"role": "Eng", "company": "x"}, {"profile": {"name": "Deniz Örnek"}}) == \
        "Deniz Ornek - Eng - X.pdf"

    # a role with characters a filesystem dislikes must not produce a broken name
    got = A.download_name({"role": 'Eng/Ops: "lead"', "company": "x"}, bank)
    assert not set(got) & set('\\/:*?"<>|') and got.endswith(".pdf")

    # and an empty bank still yields something sendable
    assert A.download_name({"role": "", "company": ""}, {}) == "resume.pdf"


def test_tailoring_runs_at_the_effort_the_env_asks_for(monkeypatch):
    """Effort is most of the wait and most of the bill, so it must actually reach the call."""
    import anthropic
    captured = {}

    class FakeMessages:
        def parse(self, **kwargs):
            captured.update(kwargs)
            r = type("Resp", (), {})()
            r.usage = type("U", (), {"input_tokens": 10, "output_tokens": 10,
                                     "cache_read_input_tokens": 0})()
            r.stop_reason = "end_turn"
            r.parsed_output = _tailored(_small(BANK))
            return r

    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: type("C", (), {"messages": FakeMessages()})())
    monkeypatch.setattr(T, "PROVIDER", "anthropic")
    monkeypatch.setattr(T, "EFFORT", "low")
    T.tailor("a posting", bank=BANK)
    assert captured["output_config"] == {"effort": "low"}

    captured.clear()
    monkeypatch.setattr(T, "EFFORT", "high")
    T.tailor("a posting", bank=BANK)
    assert captured["output_config"] == {"effort": "high"}


def _one_app(client, monkeypatch, tmp_path):
    monkeypatch.setattr(A, "BANK_PATH", tmp_path / "content.yaml")
    monkeypatch.setattr(T, "tailor", lambda *a, **k: _tailored(_small(BANK)))
    return client.post("/api/apps", json={"company": "Acme", "role": "Eng", "jd": "x", "url": ""}).json()


def test_reordering_points_is_allowed_and_citations_still_hold(client, monkeypatch, tmp_path):
    """Positional ids made this a silent corruption. Stable ids make it a no-op."""
    from aligncv.render import bullet_index

    b = _one_app(client, monkeypatch, tmp_path)
    cited = b["state"]["selection"]["experience"][0]["bullets"][0]["sources"][0]
    meant = bullet_index(BANK)[cited]

    bank = json.loads(json.dumps(BANK))
    entry = next(i for i in bank["experience"] if i["id"] == cited.split(".")[0])
    entry["bullets"].reverse()

    assert client.put("/api/bank", json=bank).status_code == 200
    saved = A.yaml.safe_load((tmp_path / "content.yaml").read_text())
    assert bullet_index(saved)[cited] == meant, "the citation came to mean something else"


def test_deleting_a_cited_point_is_still_refused(client, monkeypatch, tmp_path):
    b = _one_app(client, monkeypatch, tmp_path)
    cited = b["state"]["selection"]["experience"][0]["bullets"][0]["sources"][0]
    bank = json.loads(json.dumps(BANK))
    entry = next(i for i in bank["experience"] if i["id"] == cited.split(".")[0])
    entry["bullets"] = [x for x in entry["bullets"] if x["id"] != cited]
    r = client.put("/api/bank", json=bank)
    assert r.status_code == 409 and "a point it quotes" in r.json()["detail"]
    assert "Eng at Acme" in r.json()["detail"]        # named, not a slug


def test_removing_a_skill_in_use_is_refused(client, monkeypatch, tmp_path):
    """validate_sources rejects unknown skills at render time, so removal breaks saved work."""
    b = _one_app(client, monkeypatch, tmp_path)
    in_use = next(iter(b["state"]["selection"]["skills"].values()))[0]

    bank = json.loads(json.dumps(BANK))
    for group, items in bank["skills"].items():
        bank["skills"][group] = [s for s in items if s != in_use]

    r = client.put("/api/bank", json=bank)
    assert r.status_code == 409 and in_use in r.json()["detail"]
    assert "/" not in r.json()["detail"].split(" still needs")[0]   # a name, not a path


def test_an_unreadable_application_does_not_take_down_the_rest(client, monkeypatch, tmp_path):
    b = _one_app(client, monkeypatch, tmp_path)
    bad = A.APPS / "acme" / "broken"
    bad.mkdir(parents=True)
    (bad / "state.json").write_text('{"company": "acme", "role": "Eng"')   # truncated
    tree = client.get("/api/tree")
    assert tree.status_code == 200
    assert any(a["slug"] == b["slug"] for c in tree.json() for a in c["apps"])


def test_an_entry_with_no_points_is_refused_before_latex_sees_it(client, monkeypatch, tmp_path):
    b = _one_app(client, monkeypatch, tmp_path)
    sel = json.loads(json.dumps(b["state"]["selection"]))
    sel["experience"][0]["bullets"] = []
    r = client.put(f"/api/apps/{b['company']}/{b['slug']}", json={"selection": sel})
    assert r.status_code == 400 and "no points" in r.json()["detail"]


def test_a_malformed_selection_is_a_400_not_a_crash(client, monkeypatch, tmp_path):
    b = _one_app(client, monkeypatch, tmp_path)
    for bad in ({"experience": [{"id": "lumen"}]},          # no bullets key
                {"experience": [{"bullets": []}]},            # no id
                {"skills": ["Go"]},                           # wrong type
                {"experience": [{"id": "lumen", "bullets": ["a string"]}]}):
        r = client.put(f"/api/apps/{b['company']}/{b['slug']}", json={"selection": bad})
        assert r.status_code == 400, f"{bad} produced {r.status_code}"


def test_capture_cannot_inject_script_into_the_page(client):
    r = client.post("/capture", data={"text": 'Job </script><script>alert(1)</script>', "url": ""})
    assert r.status_code == 200
    body = r.text
    assert "</script><script>alert(1)" not in body     # the payload must not close the tag
    assert "\\u003c/script" in body


def test_editing_a_cited_point_in_place_is_allowed(client, monkeypatch, tmp_path):
    """Refusing a typo fix would make the bank uneditable; an edit degrades to 'reworded from'."""
    b = _one_app(client, monkeypatch, tmp_path)
    cited = b["state"]["selection"]["experience"][0]["bullets"][0]["sources"][0]

    bank = json.loads(json.dumps(BANK))
    for i in bank["experience"]:
        for x in i["bullets"]:
            if x["id"] == cited:
                x["text"] = "Edited: " + x["text"]
    assert client.put("/api/bank", json=bank).status_code == 200


def test_a_new_point_is_given_a_stable_id_on_save(client, monkeypatch, tmp_path):
    _one_app(client, monkeypatch, tmp_path)
    bank = json.loads(json.dumps(BANK))
    bank["projects"][0]["bullets"].append({"text": "A point typed into the editor."})
    assert client.put("/api/bank", json=bank).status_code == 200
    saved = A.yaml.safe_load((tmp_path / "content.yaml").read_text())
    added = saved["projects"][0]["bullets"][-1]
    assert added["id"].startswith("beacon.") and len(added["id"]) > len("beacon.")


def _reqs(*specs):
    """(text, hard, met) or (text, hard, met, checkable)."""
    return [T.Requirement(text=s[0], hard=s[1], met=s[2], evidence="",
                          checkable=s[3] if len(s) > 3 else True) for s in specs]


def test_fit_verdict_says_do_not_bother_when_it_should():
    weak = T.fit_verdict(_reqs(("Kubernetes", True, False), ("Kafka", True, False),
                               ("Go", True, True), ("SQL", False, False)))
    assert weak["headline"] == "Weak fit"
    assert "better spent elsewhere" in weak["advice"]
    assert weak["met"] == 1 and weak["total"] == 4
    assert weak["hard_unmet"] == ["Kubernetes", "Kafka"]

    caveat = T.fit_verdict(_reqs(("Kubernetes", True, False), ("Go", True, True),
                                 ("Redis", True, True), ("SQL", True, True)))
    assert caveat["headline"] == "Worth applying, with a caveat"
    assert "Kubernetes" in caveat["advice"]

    strong = T.fit_verdict(_reqs(("Go", True, True), ("Redis", True, True)))
    assert strong["headline"] == "Strong fit"

    soft = T.fit_verdict(_reqs(("Go", True, True), ("Kubernetes", False, False)))
    assert soft["headline"] == "Good fit" and soft["hard_unmet"] == []

    assert T.fit_verdict([])["headline"] == "Not enough to judge"


def test_a_requirement_no_resume_can_show_is_not_scored_against_him():
    """A studio asking for passion for its game, strong communication and close collaboration
    was three unmet hard requirements deep before the real gap — one engine — was counted. No
    content bank can back a disposition, so counting them told him to skip a job he could do.
    """
    reqs = _reqs(("Unity and C#", True, False), ("CS degree", True, True),
                 ("Programming fundamentals", True, True),
                 ("Passion for Match Villains", True, False, False),
                 ("Strong communication skills", True, False, False),
                 ("Close collaboration with developers", True, False, False))
    v = T.fit_verdict(reqs)
    assert v["total"] == 3 and v["met"] == 2, "only what a resume can show is counted"
    assert v["hard_unmet"] == ["Unity and C#"]
    assert v["headline"] == "Worth applying, with a caveat"
    assert "Passion" not in v["advice"] and "communication" not in v["advice"]

    # and a posting that asks for nothing else is not scored at all
    assert T.fit_verdict(_reqs(("Passion for games", True, False, False)))["headline"] \
        == "Not enough to judge"


def test_partial_is_never_a_hard_gap():
    """"Mastery of TensorFlow, PyTorch, Theano, Microsoft Cognitive Toolkit" with a PyTorch
    project was marked unmet and counted against him as a hard requirement."""
    v = T.fit_verdict(_reqs(("Mastery of TensorFlow, PyTorch, Theano, CNTK", True, "partial"),
                            ("Python", True, "met"), ("Dataset preprocessing", True, "partial")))
    assert v["hard_unmet"] == []
    assert (v["met"], v["partial"], v["total"]) == (1, 2, 3)
    assert v["headline"] == "A stretch"      # not Weak, not a caveat: nothing is missing outright


def test_weak_fit_needs_two_hard_gaps_and_under_half_met():
    two_gaps = [("Kubernetes", True, "unmet"), ("Kafka", True, "unmet")]
    # one hard gap alone is a caveat, however little else is met
    assert T.fit_verdict(_reqs(("Kubernetes", True, "unmet"), ("Go", False, "unmet")))["headline"] \
        == "Worth applying, with a caveat"
    # two gaps with exactly half met (partial counting half) is not under half
    half = T.fit_verdict(_reqs(*two_gaps, ("Go", True, "met"), ("SQL", False, "partial"),
                               ("Redis", False, "partial"), ("Vim", False, "met")))
    assert half["headline"] == "Worth applying, with a caveat"
    # one fewer met and it is
    under = T.fit_verdict(_reqs(*two_gaps, ("Go", True, "met"), ("SQL", False, "partial"),
                                ("Redis", False, "partial"), ("Vim", False, "unmet")))
    assert under["headline"] == "Weak fit"
    # plenty met: two gaps in a long list is a caveat
    assert T.fit_verdict(_reqs(*two_gaps, *[(f"S{i}", True, "met") for i in range(6)]))["headline"] \
        == "Worth applying, with a caveat"


def test_advice_names_three_gaps_in_short_phrases():
    gaps = [("Strong skills in writing maintainable, scalable code, with knowledge of SOLID", True, "unmet"),
            ("Godot engine such as 4.x experience", True, "unmet"),
            ("Shipped titles including at least one live game", True, "unmet"),
            ("Kafka", True, "unmet"), ("Kubernetes (production)", True, "unmet")]
    v = T.fit_verdict(_reqs(*gaps, ("Go", True, "met")))
    assert v["headline"] == "Weak fit"
    assert len(v["hard_unmet"]) == 5, "the full list stays available to the UI"
    assert "You do not meet Strong skills in writing maintainable, Godot engine, Shipped titles and 2 more," \
        in v["advice"]
    assert "SOLID" not in v["advice"] and "Kafka" not in v["advice"]
    long_one = T.short_gap("Experience building and operating distributed systems at very large scale")
    assert len(long_one) <= 63 and long_one.endswith("...")
    assert T.short_gap("Kubernetes (production)") == "Kubernetes"


def test_a_saved_state_from_before_partial_still_loads():
    """Old state.json holds a boolean `met` and sometimes no `checkable`."""
    old = T.Gaps.model_validate({"requirements": [
        {"text": "Go", "hard": True, "met": True, "evidence": "x"},
        {"text": "Rust", "hard": True, "met": False, "evidence": "y", "checkable": True},
        {"text": "Passion", "hard": True, "met": False, "evidence": "z", "checkable": False}],
        "keywords_absent": []})
    assert [r.met for r in old.requirements] == ["met", "unmet", "unmet"]
    assert [r.checkable for r in old.requirements] == [True, True, False]
    v = T.fit_verdict(old.requirements)
    assert (v["met"], v["partial"], v["total"], v["hard_unmet"]) == (1, 0, 2, ["Rust"])


def test_fit_never_reports_a_percentage():
    """A ratio implies a precision this method does not have."""
    v = T.fit_verdict(_reqs(("Go", True, True), ("Kubernetes", True, False), ("Kafka", False, False)))
    assert "%" not in json.dumps(v)


def test_a_fill_that_overshoots_hands_back_the_short_draft(client, monkeypatch):
    """The fill guard is the only branch that can take a valid draft and make it invalid.

    A page with room left is a blemish. A two-page resume is a broken one, so when the
    model answers the fill request with something that no longer fits, the thin draft it
    was given stands.
    """
    calls = []

    def fake(*a, **k):
        calls.append(k.get("note"))
        # the first draft is thin enough to trip the fill guard; the fill overshoots
        return _tailored(full_selection(BANK) if k.get("note") else _small(BANK))

    monkeypatch.setattr(T, "tailor", fake)
    state = client.post("/api/apps", json={"company": "Acme", "role": "Eng",
                                           "jd": "x", "url": ""}).json()["state"]
    assert len(calls) == 2 and "exactly one page" in calls[1]
    assert state["pages"] == 1
    assert state["selection"] == _small(BANK)
    assert "the shorter draft stands" in state["messages"][-1]["content"]


def _reserve_after_small(bank):
    """What _small leaves out, as the model would offer it: the next projects, best first."""
    full = full_selection(bank)
    return [{"section": "projects", "id": p["id"], "tech": p.get("tech") or [],
             "bullets": p["bullets"][:2], "why": f"{p['id']} adds depth"}
            for p in full["projects"][1:4]]


def test_a_short_page_fills_from_the_reserve_without_another_call(client, monkeypatch):
    """The fill was a second 40-80s model call guessing at a length it could not see. With a
    reserve in hand it is a few one-second renders."""
    calls = []

    def fake(*a, **k):
        calls.append(k.get("note"))
        return _tailored(_small(BANK), reserve=_reserve_after_small(BANK))

    monkeypatch.setattr(T, "tailor", fake)
    state = client.post("/api/apps", json={"company": "Acme", "role": "Eng",
                                           "jd": "x", "url": ""}).json()["state"]
    assert len(calls) == 1, "the reserve should have closed the gap with no fill call"
    assert state["pages"] == 1
    added = [p["id"] for p in state["selection"]["projects"][1:]]
    assert added and added == [r["id"] for r in _reserve_after_small(BANK)][:len(added)]
    assert "filled the page from the reserve" in state["messages"][-1]["content"]
    assert state["reasons"][-1]["title"] == "Filled the page from the reserve"
    assert all(r["id"] not in added for r in state["reserve"]), "used items leave the reserve"


def test_filling_from_the_reserve_never_compiles_the_same_page_twice_in_a_row(client, monkeypatch):
    """Each compile is about a second. The fill used to measure the page render_state had just
    compiled, and compile once more at the end even when the last try was the one kept."""
    from aligncv.render import render_tex
    monkeypatch.setattr(T, "tailor", lambda *a, **k: _tailored(_small(BANK),
                                                                reserve=_reserve_after_small(BANK)))
    texts, real = [], A.timed_compile

    def counting(tex, d):
        texts.append(tex)
        return real(tex, d)
    monkeypatch.setattr(A, "timed_compile", counting)
    r = client.post("/api/apps", json={"company": "Acme", "role": "Eng", "jd": "x", "url": ""})
    state = r.json()["state"]
    assert len(state["selection"]["projects"]) > 1, "the reserve was used"
    assert all(a != b for a, b in zip(texts, texts[1:])), "no page compiled twice in a row"
    # base page + one try per reserve item that was looked at (3 offered), and not one more
    assert len(texts) <= 1 + len(_reserve_after_small(BANK))
    d = A.APPS / "acme" / r.json()["slug"]
    assert (d / "resume.tex").read_text() == render_tex(state["selection"], BANK) == texts[-1]


def test_a_short_page_is_filled_to_where_full_pages_sit_not_just_past_the_trigger(monkeypatch, tmp_path):
    # Stopping at the first item under 0.16 left Comet Games at 0.154 with reserve items unused.
    from aligncv import pack
    seen = {}

    def fill(sel, reserve, measure, min_gap, known=None):
        seen["target"] = min_gap
        return sel, [], 0.12
    monkeypatch.setattr(pack, "fill", fill)
    monkeypatch.setattr(A, "timed_compile", lambda tex, d: (tmp_path / "resume.pdf", 1))
    state = {"selection": full_selection(BANK), "reserve": [{"id": "x"}], "messages": []}
    assert A.fill_from_reserve(tmp_path, state, BANK, None) is True   # 0.12 is under the trigger
    assert seen["target"] == A.FULL_GAP < A.MIN_BOTTOM_GAP


def test_an_exhausted_reserve_still_buys_the_model_fill(client, monkeypatch):
    """The reserve is a fast path, not the only path: a page it cannot fill still gets filled."""
    calls = []

    def fake(*a, **k):
        calls.append(k.get("note"))
        if k.get("note"):
            return _tailored(_mid(BANK))
        # one bullet already on the page, reworded: adds nothing, so the reserve is spent at once
        dup = _small(BANK)["projects"][0]
        return _tailored(_small(BANK), reserve=[{"section": "projects", "id": dup["id"], "tech": [],
                                                 "bullets": dup["bullets"][:1], "why": "again"}])

    monkeypatch.setattr(T, "tailor", fake)
    state = client.post("/api/apps", json={"company": "Acme", "role": "Eng",
                                           "jd": "x", "url": ""}).json()["state"]
    assert len(calls) == 2 and "blank band" in calls[1]
    assert state["pages"] == 1 and state["selection"] == _mid(BANK)


def test_a_trim_that_overshoots_gets_the_page_filled_back_out(client, monkeypatch):
    """Trim and fill used to be exclusive branches off one render, so a trim that cut two
    entries to lose six lines left a page a quarter empty and nothing ever looked at it.
    """
    calls = []

    def fake(*a, **k):
        note = k.get("note") or ""
        calls.append(note)
        if not note:
            return _tailored(full_selection(BANK))      # first draft spills past one page
        if "exactly one" in note and "blank band" not in note:
            return _tailored(_small(BANK))              # the trim overshoots into a short page
        return _tailored(_mid(BANK))                    # the fill lands it

    monkeypatch.setattr(T, "tailor", fake)
    state = client.post("/api/apps", json={"company": "Acme", "role": "Eng",
                                           "jd": "x", "url": ""}).json()["state"]
    assert len(calls) == 3, "the trim's leftover gap has to buy the fill call"
    assert "blank band" in calls[2]
    assert state["pages"] == 1 and state["selection"] == _mid(BANK)
    assert any("auto-filled" in m["content"] for m in state["messages"])


def test_a_rejected_draft_buys_one_retry_with_the_complaint_handed_back(monkeypatch):
    """One dropped character in a cited id used to throw away a paid-for minute of work."""
    good = _small(BANK)
    bad = {**good, "experience": [{**good["experience"][0],
                                   "bullets": [{"text": "Built things.", "sources": ["nope.1"]}]}]}
    seen = []

    def fake_call(system, messages, schema, provider=None, **k):
        seen.append((k.get("kind"), messages[-1]["content"]))
        return _tailored(bad if len(seen) == 1 else good).model_copy()

    monkeypatch.setattr(T, "call", fake_call)
    out = T.tailor("a job", bank=BANK)

    assert len(seen) == 2, "the first rejection should have been retried"
    assert T.to_selection_dict(out.selection) == good
    # the retry has to say what was wrong, or it is just a second roll of the dice
    assert "nope.1" in seen[1][1] and "character for character" in seen[1][1]
    # and it is logged under its own name, so the usage log shows what a retry costs
    assert seen[0][0] == "tailor" and seen[1][0] == "tailor-retry"


def test_a_draft_rejected_twice_reaches_the_caller(monkeypatch):
    """Retrying forever would spend real money on a model that cannot copy an id."""
    good = _small(BANK)
    bad = {**good, "experience": [{**good["experience"][0],
                                   "bullets": [{"text": "Built things.", "sources": ["nope.1"]}]}]}
    calls = []

    def fake_call(system, messages, schema, provider=None, **k):
        calls.append(k.get("kind"))
        return _tailored(bad).model_copy()

    monkeypatch.setattr(T, "call", fake_call)
    with pytest.raises(ValueError, match="nope.1"):
        T.tailor("a job", bank=BANK)
    assert len(calls) == 2


def test_an_id_that_is_only_miscased_resolves_instead_of_costing_a_draft(monkeypatch):
    """The bank prints `id: microsoft` beside `org: Microsoft`, and the model reached for
    the name it could read. Twice, because the retry read the same name."""
    good = _small(BANK)
    item = good["experience"][0]
    shouty = {**good, "experience": [{"id": item["id"].upper(),
                                      "bullets": [{"text": b["text"],
                                                   "sources": [s.upper() for s in b["sources"]]}
                                                  for b in item["bullets"]]}]}
    calls = []

    def fake_call(system, messages, schema, provider=None, **k):
        calls.append(k.get("kind"))
        return _tailored(shouty).model_copy()

    monkeypatch.setattr(T, "call", fake_call)
    out = T.tailor("a job", bank=BANK)

    assert len(calls) == 1, "a miscased id should not have burned the retry"
    assert T.to_selection_dict(out.selection) == good


def test_chat_turn_with_unchanged_selection_is_treated_as_a_question(client, monkeypatch):
    """A question ('should this say X or Y') or a declined-instruction pushback both come back
    with the selection byte-identical. Neither should re-derive gaps/fit or re-render: the PDF
    on disk already matches, and re-deriving on unchanged content is pure churn."""
    b = _one_app_default(client, monkeypatch)
    old_gaps, old_fit = b["state"]["gaps"], b["state"]["fit"]

    render_calls = []
    monkeypatch.setattr(A, "render_state", lambda *a, **k: render_calls.append(1) or a[1])

    same = _tailored(b["state"]["selection"], reply="Graduation project, since it was for school.")
    monkeypatch.setattr(T, "tailor", lambda *a, **k: same)
    r = client.post(f"/api/apps/{b['company']}/{b['slug']}/chat",
                    json={"message": "Quick question: graduation or personal project?"})
    assert r.status_code == 200
    state = r.json()["state"]
    assert state["gaps"] == old_gaps and state["fit"] == old_fit   # kept, not re-derived
    assert render_calls == []                                     # no re-render at all
    assert state["messages"][-2] == {"role": "user", "content": "Quick question: graduation or personal project?"}
    assert state["messages"][-1] == {"role": "assistant", "content": "Graduation project, since it was for school."}
    # and it actually persisted
    assert A.read_state(A.APPS / b["company"] / b["slug"])["messages"][-1]["content"] == same.reply


def _req(text, met):
    return T.Requirement(text=text, hard=True, met=met, evidence="lumen", checkable=True,
                         eligibility=False, core=False)


def _edit_returning_new_gaps(client, monkeypatch):
    """A draft, then a chat edit whose answer moves the page and also rescores a requirement."""
    first = _tailored(_small(BANK))
    first.gaps = T.Gaps(requirements=[_req("Python", "partial")], keywords_absent=[])
    monkeypatch.setattr(T, "tailor", lambda *a, **k: first)
    b = client.post("/api/apps", json={"company": "Acme", "role": "Eng", "jd": "x", "url": ""}).json()
    changed = _small(BANK)
    changed["experience"] = changed["experience"][:0]   # visibly different from the original
    new = _tailored(changed, reply="Cut the experience section as asked.")
    new.gaps = T.Gaps(requirements=[_req("Go", "met")], keywords_absent=[])
    seen = {}

    def fake_tailor(*a, **k):
        seen.update(k)
        return new
    monkeypatch.setattr(T, "tailor", fake_tailor)

    render_calls = []

    def fake_render(d, state, bank, **k):
        render_calls.append(state["selection"])
        state["pages"] = 1
        return state
    monkeypatch.setattr(A, "render_state", fake_render)
    return b, changed, seen, render_calls


def test_chat_edit_on_the_same_bank_keeps_the_verdicts(client, monkeypatch):
    """Verdicts are judged against the bank, so moving bullets cannot change them. Taking the
    model's fresh answer anyway is what turned a Good fit into A stretch on unchanged content."""
    b, changed, seen, render_calls = _edit_returning_new_gaps(client, monkeypatch)
    old_gaps, old_fit = b["state"]["gaps"], b["state"]["fit"]

    r = client.post(f"/api/apps/{b['company']}/{b['slug']}/chat", json={"message": "Drop experience."})
    assert r.status_code == 200
    state = r.json()["state"]
    assert state["selection"] == changed
    assert render_calls == [changed]                    # the page still moves and re-renders
    assert state["gaps"]["requirements"] == old_gaps["requirements"] and state["fit"] == old_fit
    assert seen.get("note") is None                     # nothing to re-judge, so no note


def test_missing_keywords_follow_the_page_even_on_the_same_bank(client, monkeypatch):
    """What the page leaves out depends on the page: a cut bullet can take a term with it."""
    b, changed, seen, render_calls = _edit_returning_new_gaps(client, monkeypatch)
    T_new = T.tailor()                                   # the fake: same object every call
    T_new.gaps.keywords_absent = ["Kafka"]
    r = client.post(f"/api/apps/{b['company']}/{b['slug']}/chat", json={"message": "Drop experience."})
    state = r.json()["state"]
    assert state["gaps"]["keywords_absent"] == ["Kafka"]
    assert state["gaps"]["requirements"] == b["state"]["gaps"]["requirements"]


def test_chat_edit_after_a_bank_change_rejudges_against_the_old_lines(client, monkeypatch):
    """New evidence in the bank is a real reason to rescore. The previous lines go along, so the
    model rescores them rather than splitting the posting into a different list."""
    b, changed, seen, render_calls = _edit_returning_new_gaps(client, monkeypatch)
    old_texts = [q["text"] for q in b["state"]["gaps"]["requirements"]]
    grown = {**BANK, "skills": {**BANK["skills"], "Languages": BANK["skills"]["Languages"] + ["Zig"]}}
    monkeypatch.setattr(A, "load_bank", lambda *a, **k: grown)

    r = client.post(f"/api/apps/{b['company']}/{b['slug']}/chat", json={"message": "Drop experience."})
    state = r.json()["state"]
    assert state["gaps"]["requirements"][0]["text"] == "Go"
    assert state["gaps_bank"] == A.bank_fingerprint(grown)
    assert "bank changed" in seen["note"] and all(t in seen["note"] for t in old_texts)


def test_a_never_claim_edit_is_not_a_bank_change(client, monkeypatch):
    """never_claim corrects wording; a rule about where one bullet may go is no reason to rescore."""
    b, changed, seen, render_calls = _edit_returning_new_gaps(client, monkeypatch)
    ruled = {**BANK, "never_claim": [*BANK.get("never_claim", []), "Never say Zig."]}
    monkeypatch.setattr(A, "load_bank", lambda *a, **k: ruled)

    r = client.post(f"/api/apps/{b['company']}/{b['slug']}/chat", json={"message": "Drop experience."})
    assert r.json()["state"]["gaps"] == b["state"]["gaps"]


def test_a_draft_from_before_fingerprints_is_judged_once_then_held(client, monkeypatch):
    b, changed, seen, render_calls = _edit_returning_new_gaps(client, monkeypatch)
    d = A.APPS / b["company"] / b["slug"]
    legacy = A.read_state(d)
    legacy.pop("gaps_bank")
    A.write_state(d, legacy)

    r = client.post(f"/api/apps/{b['company']}/{b['slug']}/chat", json={"message": "Drop experience."})
    state = r.json()["state"]
    assert state["gaps"]["requirements"][0]["text"] == "Go"
    assert state["gaps_bank"] == A.bank_fingerprint(BANK)
    assert seen.get("note") is None    # no fingerprint to compare, so no claim the bank changed


def _one_app_default(client, monkeypatch):
    monkeypatch.setattr(T, "tailor", lambda *a, **k: _tailored(_small(BANK)))
    return client.post("/api/apps", json={"company": "Acme", "role": "Eng", "jd": "x", "url": ""}).json()


def test_pushback_rule_names_what_is_lost_and_lets_him_overrule(monkeypatch):
    """The rule must tell the model to hold a materially bad instruction to a real bar, not just
    be extra polite about complying. Concrete, checkable pieces of that instruction:
    - it applies only when the change is CLEARLY bad, not any ordinary instruction
    - a refusal keeps the selection as given (checked structurally in the tests above)
    - repeating the same instruction (visible via history) is not challenged a second time
    """
    assert "CLEARLY bad" in T.RULES
    assert "do NOT apply it" in T.RULES
    assert "Twice is Deniz overruling you" in T.RULES
    # still governed by the same brace/dash constraints as the rest of the prompt
    assert T.RULES.count("{") == 1 and T.RULES.count("}") == 1


def test_an_id_that_is_not_in_the_bank_is_still_refused(monkeypatch):
    """Case folding must not become a back door: only an id the bank already has resolves."""
    good = _small(BANK)
    bad = {**good, "experience": [{**good["experience"][0], "id": "Microsofd"}]}
    monkeypatch.setattr(T, "call", lambda *a, **k: _tailored(bad).model_copy())
    with pytest.raises(ValueError, match="Microsofd"):
        T.tailor("a job", bank=BANK)


def test_auth_failure_names_the_selected_providers_key(monkeypatch):
    """A rejected OpenAI key used to send him to ANTHROPIC_API_KEY, the wrong line of .env."""
    class AuthenticationError(Exception):
        pass

    monkeypatch.setattr(A, "provider", lambda: "openai")
    msg = A.model_error(AuthenticationError("Error code: 401 - Your API key has been invalidated."))
    assert "OPENAI_API_KEY" in msg and "ANTHROPIC" not in msg

    monkeypatch.setattr(A, "provider", lambda: "anthropic")
    assert "ANTHROPIC_API_KEY" in A.model_error(AuthenticationError("401"))


def test_an_empty_balance_is_billing_not_rate_limiting():
    """OpenAI sends an exhausted balance as a 429; it was shown as "wait a moment", which never clears."""
    class RateLimitError(Exception):
        pass

    msg = A.model_error(RateLimitError(
        "Error code: 429 - {'error': {'message': 'You have no credits remaining.', "
        "'type': 'insufficient_quota', 'code': 'credit_balance_exhausted'}}"))
    assert "billing" in msg and "rate limiting" not in msg
    assert "rate limiting" in A.model_error(RateLimitError("Error code: 429 - Too many requests"))


def test_openrouter_runs_the_openai_path_with_its_own_key_url_and_model(monkeypatch):
    """OpenRouter credit kept the app running when the OpenAI balance ran out."""
    seen = {}

    class Client:
        def __init__(self, **kw):
            seen.update(kw)

    import openai
    monkeypatch.setattr(openai, "OpenAI", Client)
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-key")
    monkeypatch.setattr(T, "_CLIENTS", {})
    T._client("openrouter")
    assert seen["api_key"] == "or-key" and seen["base_url"] == T.OPENROUTER_URL

    calls = []
    monkeypatch.setattr(T, "_call_openai", lambda *a: calls.append(a[-1]))
    T.call("s", [], None, provider="openrouter")
    assert calls == ["openrouter"] and "openrouter" in A.PROVIDERS


def test_a_project_label_that_gains_words_falls_back_to_the_banks():
    """gpt-6-luna put match3's subtitle in its empty context twice, and the draft was thrown away."""
    bank = {"projects": [{"id": "match3", "context": "", "bullets": []},
                         {"id": "cap", "context": "TT AI Bootcamp Capstone", "bullets": []}]}
    sel = T.Selection.model_construct(education=[], experience=[], projects=[
        T.ProjectItem(id="match3", context="Grid, matching and board-state systems", tech=[], bullets=[]),
        T.ProjectItem(id="cap", context="TT AI Bootcamp", tech=[], bullets=[])])
    T._canonicalise_ids(sel, bank)
    assert [p.context for p in sel.projects] == ["", "TT AI Bootcamp"]


def test_a_page_backed_mostly_in_part_is_a_stretch_not_a_good_fit():
    """gpt-6-sol scored a posting 0 met, 4 partial of 4, and the verdict said Good fit."""
    reqs = [T.Requirement(text=f"r{n}", hard=True, met="partial", evidence="", checkable=True)
            for n in range(4)]
    v = T.fit_verdict(reqs)
    assert v["headline"] == "A stretch" and "probe the partial" in v["advice"]
    reqs[0].met = reqs[1].met = "met"
    assert T.fit_verdict(reqs)["headline"] == "Good fit"


def test_a_company_note_that_restates_one_already_there_is_not_written_again(client, monkeypatch):
    """Real notes from applications/: the rewordings piled up, eleven of them at Comet Games."""
    first = "Comet Games values quick prototypes that move into production and tight collaboration with designers and artists."
    for note in (first,
                 "Comet Games prizes quick prototypes moving into production and tight collaboration with designers and artists.",
                 "Comet Games pushes quick prototypes into production and expects tight collaboration with designers and artists."):
        A.apply_note("comet-games", note)
    notes = A.read_notes("comet-games")
    assert notes.count("\n- ") == 1 and first in notes

    # a different fact about the same company is still news
    A.apply_note("comet-games", "They pay new grads a stated monthly net salary and relocate them to Istanbul.")
    assert A.read_notes("comet-games").count("\n- ") == 2

    # Kestrel: the quant desk and the iOS team share no words, and both stay
    A.apply_note("kestrel", "Kestrel pairs Go execution services with Python research and backtesting for crypto hedging.")
    A.apply_note("kestrel", "Kestrel's Mobile team expects weekly App Store releases and owns its SwiftUI design system.")
    A.apply_note("kestrel", "Kestrel's quantitative developer role pairs Go execution services with Python research.")
    assert A.read_notes("kestrel").count("\n- ") == 2


@pytest.mark.parametrize("line, years", [
    ("3+ years of experience in Python", 3), ("Minimum 5 years backend", 5), ("2-4 yrs ML", 2),
    ("En az 3 yıl deneyim", 3), ("3 yıl ve üzeri tecrübe", 3), ("10 yıllık deneyim", 10),
    ("three years of experience", 3), ("Experience with Python 3.11", 0), ("1+ year with React", 1),
])
def test_years_asked_reads_english_and_turkish(line, years):
    assert T.years_asked(line) == years


def test_years_out_of_reach_is_too_senior_not_a_caveat():
    # The first search's reads: a single hard gap of "5+ years" came out "worth applying, with a
    # caveat" and told a new graduate to apply.
    reqs = _reqs(("5+ years of backend development", True, False), ("Go", True, True), ("SQL", True, True))
    v = T.fit_verdict(reqs)
    assert v["headline"] == "Too senior" and "5+ years" in v["advice"]
    # a title that says who they will take wins over a years line
    assert T.fit_verdict(reqs, "Junior Backend Engineer")["headline"] == "Worth applying, with a caveat"
    # two years stays a caveat: that is a conversation, not a wall
    assert T.fit_verdict(_reqs(("2+ years with Go", True, False), ("SQL", True, True)))["headline"] \
        == "Worth applying, with a caveat"
    # partly met years are still short: "at least 5 years of full-stack experience" scored partial
    # on two internships came out "Good fit" in the 11 Oct re-score
    assert T.fit_verdict(_reqs(("5+ years full-stack", True, "partial"), ("SQL", True, True)))["headline"] \
        == "Too senior"


def test_an_unmet_eligibility_condition_rules_the_job_out():
    # "Based in Greece" came out "worth applying, with a caveat", one gap beside A/B testing
    req = lambda text, met, elig=True: T.Requirement(text=text, hard=True, met=met, evidence="",
                                                     checkable=True, eligibility=elig)
    v = T.fit_verdict([req("Based in Greece", "unmet"), req("Python", "met", False), req("SQL", "met", False)])
    assert v["headline"] == "Not eligible" and "Based in Greece" in v["advice"]
    # a junior title does not change where they must be based, and partly based is not based
    assert T.fit_verdict([req("Work on-site in Izmir", "partial"), req("Python", "met", False)],
                         "Junior Data Analyst")["headline"] == "Not eligible"
    # met eligibility is just a met requirement
    assert T.fit_verdict([req("Based in Istanbul", "met"), req("Python", "met", False)])["headline"] == "Strong fit"
    # reads saved before the field existed are scored as they were
    old = T.Requirement.model_validate({"text": "Based in Greece", "hard": True, "met": "unmet", "evidence": ""})
    assert old.eligibility is False and T.fit_verdict([old])["headline"] != "Not eligible"


def test_an_unmet_core_requirement_is_a_weak_fit_however_much_else_holds():
    # "Professional Arabic" on a multilingual NLP role was one caveat beside A/B testing
    req = lambda text, met, core=False: T.Requirement(text=text, hard=True, met=met, evidence="",
                                                     checkable=True, eligibility=False, core=core)
    rest = [req("Python", "met"), req("SQL", "met"), req("Embeddings", "met"), req("A/B tests", "partial")]
    v = T.fit_verdict([req("Professional working proficiency in Arabic", "unmet", True)] + rest)
    assert v["headline"] == "Weak fit" and "Arabic" in v["advice"]
    # an unmet requirement that is not core stays a caveat, and partly backed core is not ruled out
    assert T.fit_verdict([req("Arabic", "unmet")] + rest)["headline"] == "Worth applying, with a caveat"
    assert T.fit_verdict([req("Arabic", "partial", True)] + rest)["headline"] != "Weak fit"
    # reads saved before the field existed are scored as they were
    old = T.Requirement.model_validate({"text": "Arabic", "hard": True, "met": "unmet", "evidence": ""})
    assert old.core is False


def test_slug_spells_turkish_letters_instead_of_dropping_them():
    assert A.slug("Yazılım Mühendisi") == "yazilim-muhendisi"
    assert A.slug("Çınar İlaç Pharmaceuticals") == "cinar-ilac-pharmaceuticals"
    assert A.slug("Software Engineer, Backend (New Grad)") == "software-engineer-backend-new-grad"


def test_a_version_or_part_of_a_term_on_the_page_is_not_missing():
    """A page saying Python was told it lacked "Python 3.x" and "Python Standard Library"."""
    sel = full_selection(BANK)
    kept = T.drop_present_keywords(
        ["Python 3.x", "Python Standard Library", "python", "Python 3", "Kafka", "Snowflake"], sel, BANK)
    assert kept == ["Kafka", "Snowflake"]


def test_concurrent_atomic_writes_do_not_trip_over_each_others_temp_file(tmp_path):
    """A fixed `.tmp` name meant the second writer's rename found the first's file gone."""
    from concurrent.futures import ThreadPoolExecutor
    target = tmp_path / "state.json"
    texts = [f"{n}\n" * 5000 for n in range(8)]

    def hammer(text):
        for _ in range(40):
            A.write_atomic(target, text)

    with ThreadPoolExecutor(max_workers=8) as ex:
        for f in [ex.submit(hammer, t) for t in texts]:
            f.result()
    assert target.read_text() in texts, "one writer's whole file, never a mixture"
    assert list(tmp_path.iterdir()) == [target], "no temp file is left behind"


def test_a_typesetting_failure_keeps_the_paid_for_draft(client, monkeypatch):
    """The model call is the 25-200s part. Losing it to a failed compile meant paying again."""
    monkeypatch.setattr(T, "tailor", lambda *a, **k: _tailored(_small(BANK)))

    real = A.timed_compile

    def boom(tex, d):
        raise RuntimeError("tectonic failed: no network")
    monkeypatch.setattr(A, "timed_compile", boom)
    r = client.post("/api/apps", json={"company": "Acme", "role": "Eng", "jd": "x", "url": ""})
    assert r.status_code == 500
    assert "draft was saved" in r.json()["detail"] and "Rebuild PDF" in r.json()["detail"]

    tree = client.get("/api/tree").json()
    slug_ = tree[0]["apps"][0]["slug"]
    saved = client.get(f"/api/apps/acme/{slug_}").json()["state"]
    assert saved["pages"] == 0 and saved["selection"] == _small(BANK)

    monkeypatch.setattr(A, "timed_compile", real)         # the network is back
    assert client.post(f"/api/apps/acme/{slug_}/render").json()["pages"] == 1


def test_a_failed_trim_call_leaves_the_draft_standing(client, monkeypatch):
    def fake(*a, **k):
        if k.get("note"):
            raise RuntimeError("429 rate limited")
        return _tailored(full_selection(BANK))            # spills to two pages
    monkeypatch.setattr(T, "tailor", fake)
    r = client.post("/api/apps", json={"company": "Acme", "role": "Eng", "jd": "x", "url": ""})
    assert r.status_code == 200, r.text
    state = r.json()["state"]
    assert state["pages"] > 1 and state["selection"] == full_selection(BANK)
    assert "auto-fit step failed" in state["messages"][-1]["content"]


def test_a_failed_fill_call_leaves_the_short_page_as_it_was(client, monkeypatch):
    def fake(*a, **k):
        if k.get("note"):
            raise RuntimeError("timed out")
        return _tailored(_small(BANK))                    # short, with no reserve to fill from
    monkeypatch.setattr(T, "tailor", fake)
    state = client.post("/api/apps", json={"company": "Acme", "role": "Eng",
                                           "jd": "x", "url": ""}).json()["state"]
    assert state["pages"] == 1 and state["selection"] == _small(BANK)
    assert "auto-fit step failed" in state["messages"][-1]["content"]


def test_a_reserve_fill_that_raises_keeps_the_selection_and_the_pdf_that_matches(client, monkeypatch):
    from aligncv import pack
    monkeypatch.setattr(T, "tailor", lambda *a, **k: _tailored(_small(BANK),
                                                                reserve=_reserve_after_small(BANK)))

    def broken(sel, reserve, measure, min_gap):
        measure(pack.apply_reserve(sel, reserve[0]))      # leaves a candidate as the last compile
        raise RuntimeError("boom")
    monkeypatch.setattr(pack, "fill", broken)
    r = client.post("/api/apps", json={"company": "Acme", "role": "Eng", "jd": "x", "url": ""})
    assert r.status_code == 200, r.text
    state = r.json()["state"]
    assert state["selection"] == _small(BANK) and state["pages"] == 1
    assert "auto-fit step failed" in state["messages"][-1]["content"]
    from aligncv.render import render_tex
    d = A.APPS / "acme" / r.json()["slug"]
    assert (d / "resume.tex").read_text() == render_tex(_small(BANK), BANK)


def test_two_drafts_of_one_role_started_together_get_their_own_folders(client, monkeypatch):
    """state.json lands long after the folder is picked, so the Radar's two-at-once batch could
    send two postings with the same title into one folder."""
    import threading
    from concurrent.futures import ThreadPoolExecutor
    both_in = threading.Barrier(2, timeout=10)

    def slow(jd, **k):
        both_in.wait()               # neither has written state.json yet
        return _tailored(_small(BANK))
    monkeypatch.setattr(T, "tailor", slow)
    with ThreadPoolExecutor(max_workers=2) as ex:
        runs = [ex.submit(A.create_application, "Acme", "Engineer", jd, live=False)
                for jd in ("first posting", "second posting")]
        slugs = [f.result()["slug"] for f in runs]
    assert len(set(slugs)) == 2 and sorted(s.rsplit("-", 1)[-1] for s in slugs) == ["2", "engineer"]
    assert sorted((A.APPS / "acme" / s / "job.md").read_text() for s in slugs) == [
        "first posting", "second posting"]
    assert all((A.APPS / "acme" / s / "state.json").exists() for s in slugs)


def test_big_json_is_gzipped_but_the_progress_feed_is_not(client):
    """The Radar listing is megabytes; the progress feed must still arrive tick by tick."""
    gz = {"Accept-Encoding": "gzip"}
    r = client.get("/api/bank", headers=gz)
    assert r.headers.get("content-encoding") == "gzip" and r.json() == BANK
    assert "content-encoding" not in client.get("/api/bank", headers={"Accept-Encoding": "identity"}).headers

    A.open_progress("gz-job")
    A.emit("gz-job", "x" * 2000)               # well past the minimum size
    A.emit("gz-job", None)
    with client.stream("GET", "/api/progress/gz-job", headers=gz) as r:
        assert r.headers["content-type"].startswith("text/event-stream")
        assert "content-encoding" not in r.headers
        assert "x" * 2000 in "".join(r.iter_text())


def test_the_tree_reads_the_store_once_however_many_companies(client, monkeypatch):
    for company, name, created in [("acme", "2026-01-01-eng", "2026-01-01"),
                                   ("acme", "2026-02-01-ops", "2026-02-01"),
                                   ("zed", "2026-01-05-dev", "2026-01-05")]:
        d = A.APPS / company / name
        d.mkdir(parents=True)
        A.write_state(d, {"role": name, "created": created})
    (A.APPS / "empty-co").mkdir()                   # a company with nothing in it still lists
    reads = []
    real = A.load_states
    monkeypatch.setattr(A, "load_states", lambda: reads.append(1) or real())
    tree = client.get("/api/tree").json()
    assert len(reads) == 1
    assert [(c["company"], [a["slug"] for a in c["apps"]]) for c in tree] == [
        ("acme", ["2026-02-01-ops", "2026-01-01-eng"]), ("empty-co", []), ("zed", ["2026-01-05-dev"])]


def test_company_notes_are_written_atomically(client):
    r = client.put("/api/companies/Acme/notes", json={"notes": "- likes Go\n"})
    assert r.status_code == 200
    assert (A.APPS / "acme" / "company.md").read_text() == "- likes Go\n"
    assert [p.name for p in (A.APPS / "acme").iterdir()] == ["company.md"]


def test_a_general_resume_needs_no_posting_and_is_named_for_whoever_asked(client, monkeypatch):
    """Someone asks for the resume through a contact and there is no posting to tailor to."""
    seen = {}

    def fake(jd, **kw):
        seen["jd"] = jd
        return _tailored(_small(BANK))
    monkeypatch.setattr(T, "tailor", fake)
    r = client.post("/api/apps/general", json={"aim": "AI Engineer", "notes": "They work in fintech."})
    assert r.status_code == 200, r.text
    st = r.json()["state"]
    assert st["general"] and st["role"] == "AI Engineer" and r.json()["company"] == "general"
    assert seen["jd"].startswith(T.GENERAL) and "fintech" in seen["jd"]
    assert T.GENERAL in T.RULES               # the prompt knows what that first line means
    assert A.download_name(st, {"profile": {"name": "Ada Lovelace"}}) == "Ada Lovelace - AI Engineer.pdf"


def test_a_draft_that_splits_one_project_comes_back_with_it_together(monkeypatch):
    """The model named each bullet's project but still printed retail, document agent, retail."""
    sel = _small(BANK)
    bs = sel["experience"][0]["bullets"][:3]
    split = {**sel, "experience": [{**sel["experience"][0], "bullets": [
        {**bs[0], "about": "retail chatbot"}, {**bs[1], "about": "document agent"},
        {**bs[2], "about": "Retail chatbot"}]}]}
    monkeypatch.setattr(T, "call", lambda *a, **k: _tailored(split))
    out = T.to_selection_dict(T.tailor("a job", bank=BANK).selection)
    assert [b["sources"] for b in out["experience"][0]["bullets"]] == \
        [bs[0]["sources"], bs[2]["sources"], bs[1]["sources"]]
