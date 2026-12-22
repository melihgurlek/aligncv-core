"""The Radar with the boards and the model stubbed: what gets read, what gets kept, what closes."""
import json
import socket
import threading

import pytest
from fastapi.testclient import TestClient

from aligncv import app as A
from aligncv import boards as B
from aligncv import radar as R
from aligncv import tailor as T


class FrozenNow(R.datetime):
    @classmethod
    def now(cls, tz=None):
        return R.datetime(2026, 10, 12, 9, 0, tzinfo=R.timezone.utc).astimezone(tz)


def posting(id_, title, location="Istanbul", posted="2026-10-01", text=None, remote=False):
    return {"id": id_, "title": title, "location": location, "remote": remote,
            "url": f"https://jobs.lever.co/acme/{id_}", "posted": posted,
            "text": f"About {title}" if text is None else text, "employer": ""}


class Boards:
    """Serves boards.fetch from a dict that a test edits between checks."""

    def __init__(self, monkeypatch):
        self.live: dict[tuple[str, str], list | Exception] = {}
        self.calls = 0
        monkeypatch.setattr(B, "fetch", self.fetch)

    def fetch(self, ats, board):
        self.calls += 1
        found = self.live[(ats, board)]
        if isinstance(found, Exception):
            raise found
        return [{**p, "ats": ats, "board": board} for p in found]


def read_as(verdicts: dict, seen: list | None = None):
    """A stand-in for tailor.assess: met or unmet by keyword in the posting's first line."""
    def fake(text, *, bank=None, provider=None):
        title = text.splitlines()[0]
        if seen is not None:
            seen.append(title)
        met = verdicts.get(title, "met")
        if met == "boom":
            raise RuntimeError("The provider is rate limiting.")
        return T.Assessment(summary=f"{title}, summarised", pay="", requirements=[
            T.Requirement(text="Go", hard=True, met=met, evidence="Orbita", checkable=True),
            T.Requirement(text="Kubernetes", hard=True, met=met, evidence="", checkable=True)])
    return fake


@pytest.fixture
def radar(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "RADAR", tmp_path / "radar")
    monkeypatch.setattr(R, "SETTINGS", tmp_path / "settings.json")
    monkeypatch.setattr(T, "USAGE_LOG", tmp_path / "usage.jsonl")
    monkeypatch.setattr(R, "APPS", tmp_path / "applications")
    monkeypatch.setattr(R, "wait_for_network", lambda: True)
    boards = Boards(monkeypatch)
    R.save_watch({"boards": [{"company": "Acme", "ats": "lever", "board": "acme"}],
                  "filters": {"titles": ["engineer"], "exclude": ["senior"], "locations": ["istanbul", "remote"]},
                  "discover": {"linkedin": False, "workable": False},
                  "reads_per_check": 20})
    return boards


@pytest.fixture
def client(tmp_path, monkeypatch, radar):
    monkeypatch.setattr(A, "APPS", tmp_path / "applications")
    return TestClient(A.app)


def test_a_check_files_what_is_new_sets_aside_what_the_filters_rule_out_and_reads_the_rest(radar, monkeypatch):
    seen = []
    monkeypatch.setattr(T, "assess", read_as({"Backend Engineer": "unmet"}, seen))
    radar.live[("lever", "acme")] = [posting("1", "Software Engineer"), posting("2", "Backend Engineer"),
                                     posting("3", "Senior Engineer"), posting("4", "Office Manager"),
                                     posting("5", "Data Engineer", location="Berlin")]
    out = R.check()
    assert out == {"new": 5, "read": 2, "unread": 0, "closed": 0, "failed": []}
    assert sorted(seen) == ["Backend Engineer", "Software Engineer"]      # nothing set aside was paid for

    ps = R.load_store()["postings"]
    assert ps["lever:acme:1"]["read"]["fit"]["headline"] == "Strong fit"
    assert ps["lever:acme:2"]["read"]["fit"]["headline"] == "Weak fit"
    assert ps["lever:acme:3"]["set_aside"] == "“senior” in the title"
    assert ps["lever:acme:4"]["set_aside"] == "not one of your roles"
    assert ps["lever:acme:5"]["set_aside"] == "in Berlin"
    assert ps["lever:acme:1"]["company"] == "Acme"

    # a second check finds nothing new and reads nothing twice
    assert R.check() == {"new": 0, "read": 0, "unread": 0, "closed": 0, "failed": []}
    assert len(seen) == 2


def test_the_read_carries_where_the_job_is_because_the_description_often_never_says(radar, monkeypatch):
    got = []
    monkeypatch.setattr(T, "assess", lambda text, **k: got.append(text) or read_as({})(text))
    radar.live[("lever", "acme")] = [posting("1", "Platform Engineer", location="Remote", remote=True,
                                             text="Build things.")]
    R.check()
    assert got == ["Platform Engineer\nAcme · Remote · Remote\n\nBuild things."]


def test_a_posting_gone_from_its_board_closes_but_a_board_that_fails_closes_nothing(radar, monkeypatch):
    monkeypatch.setattr(T, "assess", read_as({}))
    radar.live[("lever", "acme")] = [posting("1", "Software Engineer"), posting("2", "Data Engineer")]
    R.check()

    radar.live[("lever", "acme")] = B.BoardError("could not reach the board (timed out)")
    out = R.check()
    assert out["failed"] == ["Acme (could not reach the board (timed out))"]
    assert all(p["open"] for p in R.load_store()["postings"].values())   # a timeout is not a takedown
    assert R.load_store()["boards"]["lever:acme"]["ok"] is False

    radar.live[("lever", "acme")] = [posting("2", "Data Engineer")]
    R.check()
    ps = R.load_store()["postings"]
    assert ps["lever:acme:1"]["open"] is False and ps["lever:acme:1"]["closed"]
    assert ps["lever:acme:2"]["open"] is True

    radar.live[("lever", "acme")] = [posting("1", "Software Engineer"), posting("2", "Data Engineer")]
    R.check()
    assert R.load_store()["postings"]["lever:acme:1"]["open"] is True    # reposted, so open again


def test_reads_are_capped_per_check_newest_first(radar, monkeypatch):
    seen = []
    monkeypatch.setattr(T, "assess", read_as({}, seen))
    w = R.load_watch()
    R.save_watch({**w, "reads_per_check": 2})
    radar.live[("lever", "acme")] = [posting(str(n), f"Engineer {n}", posted=f"2026-09-{n:02d}") for n in range(1, 6)]
    out = R.check()
    assert out["read"] == 2 and out["unread"] == 3
    assert sorted(seen) == ["Engineer 4", "Engineer 5"]
    # the rest are read on request, and only those
    assert R.read(R.unread(R.load_store(), R.load_watch())) == 3
    assert sorted(seen) == ["Engineer 1", "Engineer 2", "Engineer 3", "Engineer 4", "Engineer 5"]


def test_a_failed_read_keeps_what_was_paid_for_and_stops_the_rest(radar, monkeypatch):
    seen = []
    monkeypatch.setattr(R, "READ_AT_ONCE", 1)          # one at a time, so the order is certain
    monkeypatch.setattr(T, "assess", read_as({"Engineer 2": "boom"}, seen))
    radar.live[("lever", "acme")] = [posting(str(n), f"Engineer {n}", posted=f"2026-09-0{4 - n}") for n in (1, 2, 3)]
    with pytest.raises(RuntimeError, match="rate limiting"):
        R.check()
    ps = R.load_store()["postings"]
    assert ps["lever:acme:1"]["read"]                   # read before the failure, and kept
    assert not ps["lever:acme:2"].get("read") and not ps["lever:acme:3"].get("read")
    assert seen == ["Engineer 1", "Engineer 2"]         # the third never started
    assert R.unread(R.load_store(), R.load_watch()) == ["lever:acme:2", "lever:acme:3"]


def test_once_read_a_posting_keeps_the_text_its_verdict_came_from(radar, monkeypatch):
    monkeypatch.setattr(T, "assess", read_as({}))
    radar.live[("lever", "acme")] = [posting("1", "Software Engineer", text="Go and Redis.")]
    R.check()
    radar.live[("lever", "acme")] = [posting("1", "Software Engineer", text="Rust and Kafka.")]
    R.check()
    assert R.load_store()["postings"]["lever:acme:1"]["text"] == "Go and Redis."


def test_new_filters_apply_to_everything_unread_at_once(radar, monkeypatch):
    monkeypatch.setattr(T, "assess", read_as({}))
    radar.live[("lever", "acme")] = [posting("1", "Software Engineer"), posting("2", "Data Engineer", location="Berlin")]
    R.check(read_new=False)
    assert R.unread(R.load_store(), R.load_watch()) == ["lever:acme:1"]
    w = R.load_watch()
    R.save_watch({**w, "filters": {**w["filters"], "locations": ["istanbul", "berlin"]}})
    assert sorted(R.unread(R.load_store(), R.load_watch())) == ["lever:acme:1", "lever:acme:2"]


def test_smartrecruiters_text_is_fetched_only_when_a_posting_is_read(radar, monkeypatch):
    monkeypatch.setattr(T, "assess", read_as({}))
    asked = []
    monkeypatch.setattr(B, "details", lambda p: asked.append(p["id"]) or "Full description.")
    R.save_watch({**R.load_watch(), "boards": [{"company": "Wise", "ats": "smartrecruiters", "board": "Wise"}]})
    radar.live[("smartrecruiters", "Wise")] = [posting("1", "Software Engineer", text=""),
                                               posting("2", "Senior Engineer", text="")]
    R.check()
    assert asked == ["1"]
    assert R.load_store()["postings"]["smartrecruiters:Wise:1"]["text"] == "Full description."


def test_the_watchlist_refuses_what_it_cannot_check():
    with pytest.raises(ValueError, match="not a job board system"):
        R.clean_watch({"boards": [{"company": "X", "ats": "linkedin", "board": "x"}]})
    with pytest.raises(ValueError, match="not a board name"):
        R.clean_watch({"boards": [{"company": "X", "ats": "lever", "board": "../x"}]})
    with pytest.raises(ValueError, match="needs a company name"):
        R.clean_watch({"boards": [{"company": " ", "ats": "lever", "board": "x"}]})
    w = R.clean_watch({"boards": [{"company": "X", "ats": "lever", "board": "x"},
                                  {"company": "X again", "ats": "lever", "board": "x"}],
                       "filters": {"titles": [" engineer ", ""]}})
    assert len(w["boards"]) == 1 and w["filters"]["titles"] == ["engineer"]


def test_where_you_are_is_the_default_place():
    assert R.default_locations({"profile": {"location": "İstanbul, Türkiye"}}) == ["istanbul", "turkiye", "remote"]
    assert R.default_locations({"profile": {}}) == []


def test_two_checks_at_once_are_refused(radar):
    R._check_lock.acquire()
    try:
        with pytest.raises(RuntimeError, match="already running"):
            R.check()
    finally:
        R._check_lock.release()


def test_the_cost_of_a_read_is_measured_never_guessed(radar):
    assert R.cost_per_read() is None
    rows = [{"call": "assess", "usd": u} for u in (0.008, 0.009, 0.020)] + [{"call": "tailor", "usd": 1.0}]
    T.USAGE_LOG.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    assert R.cost_per_read() == 0.009


def test_the_terminal_lists_what_is_worth_a_look(radar, monkeypatch, capsys):
    monkeypatch.setattr(T, "assess", read_as({"Backend Engineer": "unmet"}))
    radar.live[("lever", "acme")] = [posting("1", "Software Engineer"), posting("2", "Backend Engineer")]
    R.main([])
    out = capsys.readouterr().out
    assert "2 new, 2 read, 0 still unread." in out
    assert "Strong fit" in out and "Software Engineer · Acme · Istanbul" in out
    assert "Backend Engineer" not in out.split("Worth a look:")[1]       # a weak fit is not worth a look


def test_notify_names_only_what_this_check_turned_up(radar, monkeypatch):
    monkeypatch.setattr(T, "assess", read_as({"Backend Engineer": "unmet"}))
    radar.live[("lever", "acme")] = [posting("1", "Software Engineer")]
    R.check()
    sent = []
    monkeypatch.setattr(R.shutil, "which", lambda name: "/usr/bin/notify-send")
    monkeypatch.setattr(R.subprocess, "run", lambda args, **k: sent.append(args))
    radar.live[("lever", "acme")] = [posting("1", "Software Engineer"), posting("2", "Data Engineer"),
                                     posting("3", "Backend Engineer")]
    R.main(["--notify"])
    [args] = sent
    assert args[3] == "Radar: 1 new posting worth a look"          # not the old one, not the weak one
    assert args[4].startswith("Strong fit: Data Engineer at Acme")

    sent.clear()
    R.main(["--notify"])                                            # nothing new, nothing said
    assert sent == []


def test_phone_alerts_only_strong_and_good_fits_and_a_down_server_is_not_an_error(radar, monkeypatch):
    monkeypatch.setattr(T, "assess", read_as({"Backend Engineer": "unmet"}))
    monkeypatch.setattr(R.shutil, "which", lambda name: None)
    posts = []

    class Resp:
        def raise_for_status(self):
            pass

    monkeypatch.setattr(R.httpx, "post", lambda url, **k: posts.append((url, k)) or Resp())
    radar.live[("lever", "acme")] = [posting("1", "Data Engineer"), posting("2", "Backend Engineer")]
    R.main(["--notify"])
    assert posts == []                                              # no topic set, nothing sent

    R.SETTINGS.write_text(json.dumps({"phone_alerts_topic": "deniz-x7"}))
    radar.live[("lever", "acme")].append(posting("3", "Software Engineer"))
    R.main(["--notify"])
    [(url, k)] = posts                                              # the new strong one only
    assert url == "https://ntfy.sh/deniz-x7"
    assert k["headers"]["Title"] == "Radar: Strong fit" and k["headers"]["Click"].endswith("/3")
    assert k["content"].decode().startswith("Software Engineer at Acme")

    def down(url, **k):
        raise R.httpx.ConnectError("no route")
    monkeypatch.setattr(R.httpx, "post", down)
    radar.live[("lever", "acme")].append(posting("4", "Platform Engineer"))
    R.main(["--notify"])                                            # says nothing, raises nothing


def test_a_check_waits_for_dns_after_wake_and_gives_up_without_checking(monkeypatch):
    tries, naps = [], []
    def resolve(host, port):
        tries.append(host)
        if len(tries) < 3:
            raise socket.gaierror(-3, "Temporary failure in name resolution")
    monkeypatch.setattr(R.socket, "getaddrinfo", resolve)
    monkeypatch.setattr(R.time, "sleep", naps.append)
    assert R.wait_for_network()
    assert len(tries) == 3 and naps == [5.0, 5.0]

    def down(host, port):
        raise socket.gaierror(-3, "Temporary failure in name resolution")
    naps.clear()
    monkeypatch.setattr(R.socket, "getaddrinfo", down)
    assert not R.wait_for_network(tries=4)
    assert len(naps) == 3                                           # no nap after the last try

    monkeypatch.setattr(R, "wait_for_network", lambda: False)
    monkeypatch.setattr(R, "check", lambda **k: pytest.fail("checked with no network"))
    with pytest.raises(SystemExit, match="No network"):
        R.main(["--notify"])


def test_recheck_closes_what_linkedin_says_closed_and_only_looks_at_what_is_worth_a_look(radar, monkeypatch):
    fit = lambda h: {"at": "2026-10-07", "summary": "", "pay": "", "requirements": [], "fit": {"headline": h}}
    base = {"ats": "linkedin", "board": "search", "open": True, "closed": "", "dismissed": False}
    R.update(lambda s: s["postings"].update({
        "linkedin:1": {**base, "id": "1", "read": fit("Strong fit"), "applicants": "40 applicants"},
        "linkedin:2": {**base, "id": "2", "read": fit("Good fit"), "applicants": "40 applicants"},
        "linkedin:3": {**base, "id": "3", "read": fit("Weak fit")},
        "linkedin:4": {**base, "id": "4"}}))
    asked = []

    def page(jid):
        asked.append(jid)
        return {"text": "", "seniority": "", "closed": jid == "1",
                "applicants": "Be among the first 25 applicants" if jid == "1" else "Over 200 applicants"}
    monkeypatch.setattr(B, "linkedin_details", page)
    assert R.recheck() == 1
    assert sorted(asked) == ["1", "2"]                              # weak and unread are not worth a fetch
    p = R.load_store()["postings"]
    assert not p["linkedin:1"]["open"] and p["linkedin:1"]["closed"]
    assert p["linkedin:1"]["applicants"] == "40 applicants"         # a closed page's count is a placeholder
    assert p["linkedin:2"]["open"] and p["linkedin:2"]["applicants"] == "Over 200 applicants"

    def throttled(jid):
        raise B.Throttled("429")
    monkeypatch.setattr(B, "linkedin_details", throttled)
    assert R.recheck() == 0                                         # stops, raises nothing


def test_a_draft_made_elsewhere_is_linked_to_the_board_copy_of_the_same_job(client, radar, monkeypatch):
    # Peak's new-grad role had a draft from its LinkedIn copy and was offered "Tailor a résumé" anew
    monkeypatch.setattr(T, "assess", read_as({}))
    d = R.APPS / "acme" / "2026-09-13-backend-new-grad"
    d.mkdir(parents=True)
    (d / "state.json").write_text(json.dumps({"company": "acme", "role": "Backend Engineer (New Grad)",
                                              "url": "https://www.linkedin.com/jobs/view/4448441109/"}))
    radar.live[("lever", "acme")] = [posting("1", "Backend Engineer (New Grad)"), posting("2", "Backend Engineer")]
    R.check()
    p = {r["id"]: r for r in client.get("/api/radar").json()["postings"]}
    assert p["1"]["app"] == "acme/2026-09-13-backend-new-grad"
    assert p["2"]["app"] == ""                                      # the non-new-grad role is another job
    assert R.load_store()["postings"]["lever:acme:1"]["app"]        # and the check saved the link
    assert R.draft_for({"ats": "linkedin", "id": "4448441109", "company": "Other", "title": "x"},
                       R.drafted()) == "acme/2026-09-13-backend-new-grad"


# ---------- the API ----------

def test_the_listing_covers_watched_boards_only_and_leaves_the_texts_out(client, radar, monkeypatch):
    monkeypatch.setattr(T, "assess", read_as({}))
    radar.live[("lever", "acme")] = [posting("1", "Software Engineer")]
    radar.live[("ashby", "old")] = [posting("9", "Software Engineer")]
    R.save_watch({**R.load_watch(), "boards": [{"company": "Acme", "ats": "lever", "board": "acme"},
                                               {"company": "Old", "ats": "ashby", "board": "old"}]})
    R.check()
    R.save_watch({**R.load_watch(), "boards": [{"company": "Acme", "ats": "lever", "board": "acme"}]})
    r = client.get("/api/radar").json()
    assert [p["key"] for p in r["postings"]] == ["lever:acme:1"]
    assert "text" not in r["postings"][0] and r["postings"][0]["read"]["summary"]
    assert list(r["boards"]) == ["lever:acme"]


def test_check_reports_and_refuses_a_second_one(client, radar, monkeypatch):
    monkeypatch.setattr(T, "assess", read_as({}))
    radar.live[("lever", "acme")] = [posting("1", "Software Engineer")]
    r = client.post("/api/radar/check", json={"job": ""})
    assert r.status_code == 200 and r.json()["summary"]["read"] == 1
    R._check_lock.acquire()
    try:
        assert client.post("/api/radar/check", json={"job": ""}).status_code == 409
    finally:
        R._check_lock.release()


def test_a_model_failure_during_a_check_is_explained(client, radar, monkeypatch):
    monkeypatch.setattr(T, "assess", read_as({"Software Engineer": "boom"}))
    radar.live[("lever", "acme")] = [posting("1", "Software Engineer")]
    r = client.post("/api/radar/check", json={"job": ""})
    assert r.status_code == 502 and "rate limiting" in r.json()["detail"].lower()
    assert R.load_store()["postings"]["lever:acme:1"]["open"]            # the fetch itself was kept


def test_dismiss_and_restore(client, radar, monkeypatch):
    monkeypatch.setattr(T, "assess", read_as({}))
    radar.live[("lever", "acme")] = [posting("1", "Software Engineer")]
    R.check()
    r = client.put("/api/radar/postings/lever:acme:1", json={"dismissed": True}).json()
    assert r["postings"][0]["dismissed"] is True
    assert client.put("/api/radar/postings/lever:acme:1", json={"dismissed": False}).json()["postings"][0]["dismissed"] is False
    assert client.put("/api/radar/postings/lever:acme:404", json={"dismissed": True}).status_code == 404


def test_tailoring_from_the_radar_links_the_application_back(client, radar, monkeypatch):
    from tests.test_app import BANK, _small, _tailored
    monkeypatch.setattr(T, "assess", read_as({}))
    radar.live[("lever", "acme")] = [posting("1", "Software Engineer", text="We need Go.")]
    R.check(read_new=False)               # tailored before the Radar ever read it
    assert R.unread(R.load_store(), R.load_watch()) == ["lever:acme:1"]
    full = client.get("/api/radar/postings/lever:acme:1").json()
    assert full["jd"] == "Software Engineer\nAcme · Istanbul\n\nWe need Go."

    monkeypatch.setattr(T, "tailor", lambda *a, **k: _tailored(_small(BANK)))
    r = client.post("/api/apps", json={"company": "Acme", "role": "Software Engineer", "jd": full["jd"],
                                       "url": full["url"], "radar": "lever:acme:1"}).json()
    assert R.load_store()["postings"]["lever:acme:1"]["app"] == f"acme/{r['slug']}"
    assert R.unread(R.load_store(), R.load_watch()) == []


def test_assess_endpoint_reads_a_pasted_posting_and_saves_nothing(client, monkeypatch, tmp_path):
    monkeypatch.setattr(T, "assess", read_as({}))
    assert client.post("/api/assess", json={"text": "short"}).status_code == 400
    r = client.post("/api/assess", json={"text": "Backend Engineer\n" + "We need Go. " * 20}).json()
    assert r["fit"]["headline"] == "Strong fit" and r["summary"] == "Backend Engineer, summarised"
    assert not (tmp_path / "applications").exists()


def test_watch_endpoint_validates(client):
    bad = client.put("/api/radar/watch", json={"boards": [{"company": "X", "ats": "monster", "board": "x"}]})
    assert bad.status_code == 400 and "monster" in bad.json()["detail"]
    ok = client.put("/api/radar/watch", json={"boards": [{"company": "Comet Games", "ats": "lever", "board": "cometgames"}],
                                              "filters": {}, "reads_per_check": 5}).json()
    assert ok["watch"]["boards"][0]["board"] == "cometgames" and ok["watch"]["reads_per_check"] == 5


def test_opening_the_radar_moves_what_counts_as_new(client):
    at = client.put("/api/radar/opened").json()["opened"]
    assert client.get("/api/radar").json()["opened"] == at


# ---------- searches ----------

def found(id_, title, company, location="Istanbul, Türkiye", posted="2026-10-09", text=""):
    return {"id": id_, "title": title, "location": location, "remote": False,
            "url": f"https://www.linkedin.com/jobs/view/{id_}/", "posted": posted, "text": text,
            "employer": company}


@pytest.fixture
def searching(radar, monkeypatch):
    """The fixture's watchlist with both searches on, served from lists a test edits."""
    live = {"linkedin": [], "workable-search": [], "asked": []}

    def li(keywords, location, days=1, pages=10):
        live["asked"].append(("linkedin", tuple(keywords), location, days))
        if isinstance(live["linkedin"], Exception):
            raise live["linkedin"]
        return list(live["linkedin"]), ""

    monkeypatch.setattr(B, "linkedin_search", li)
    monkeypatch.setattr(B, "workable_search", lambda location: list(live["workable-search"]))
    monkeypatch.setattr(B, "linkedin_details", lambda jid: {"text": f"Posting {jid}", "seniority": "Entry level",
                                                            "applicants": "34 applicants", "closed": jid == "999"})
    monkeypatch.setattr(R, "load_bank", lambda: {"profile": {"location": "Istanbul, Turkey"}})
    # The postings below are dated Oct 2026 and search postings expire SEARCH_EXPIRES_DAYS after
    # posting, so the Radar's clock stays at that week; on the real clock they all expire.
    monkeypatch.setattr(R, "datetime", FrozenNow)
    w = R.load_watch()
    R.save_watch({**w, "filters": {**w["filters"], "titles": ["engineer", "developer", "scientist", "yazılım"],
                                   "locations": ["istanbul", "turkey", "türkiye", "remote"]},
                  "discover": {"linkedin": True, "workable": True, "keywords": ["software engineer"]}})
    radar.live[("lever", "acme")] = []
    return live


def test_a_search_files_companies_nobody_named_and_sets_aside_what_is_not_software(searching, monkeypatch):
    seen = []
    monkeypatch.setattr(T, "assess", read_as({}, seen))
    searching["linkedin"] = [found("1", "Backend Engineer", "payora"),
                             found("2", "Mechanical Engineer", "Arçelik"),
                             found("3", "Yazılım Mühendisi", "STM", location="Ankara, Türkiye"),
                             found("4", "AI Trainer Engineer", "Acme Labs")]
    out = R.check()
    assert out["new"] == 4 and out["failed"] == []
    ps = R.load_store()["postings"]
    assert ps["linkedin:search:1"]["company"] == "payora"
    assert ps["linkedin:search:1"]["read"]["fit"]["headline"] == "Strong fit"
    assert ps["linkedin:search:1"]["applicants"] == "34 applicants"     # from its page, fetched to read it
    assert ps["linkedin:search:2"]["set_aside"] == "not software work"
    assert ps["linkedin:search:4"]["set_aside"] == "“trainer” in the title"
    # the user's own filters run first: "yazılım" is a role word, Ankara is in Turkey
    assert ps["linkedin:search:3"]["set_aside"] == "" and ps["linkedin:search:3"]["read"]
    assert searching["asked"] == [("linkedin", ("software engineer",), "Turkey", R.FIRST_LOOK_DAYS)]
    assert len(R.listing()["postings"]) == 4


def test_the_next_search_looks_back_only_to_the_last_one(searching, monkeypatch):
    monkeypatch.setattr(T, "assess", read_as({}))
    R.check()
    R.check()
    assert [a[3] for a in searching["asked"]] == [R.FIRST_LOOK_DAYS, 2]


def test_a_job_already_on_a_watched_board_or_found_by_both_searches_is_filed_once(searching, radar, monkeypatch):
    monkeypatch.setattr(T, "assess", read_as({}))
    radar.live[("lever", "acme")] = [posting("1", "Software Engineer")]
    searching["linkedin"] = [found("5", "Software Engineer", "Acme Inc."), found("6", "Data Engineer", "Marti")]
    searching["workable-search"] = [found("w1", "Data Engineer (Hybrid)", "Marti")]
    assert R.check(read_new=False)["new"] == 2
    ps = R.load_store()["postings"]
    assert "lever:acme:1" in ps and "linkedin:search:5" not in ps
    # whichever search answered first files Marti's opening; the other one is the same job
    assert len([k for k in ps if ps[k]["company"] == "Marti"]) == 1


def test_a_search_never_offers_a_job_you_already_have_an_application_for(searching, tmp_path, monkeypatch):
    d = tmp_path / "applications" / "coinora" / "2026-10-06-ai-engineer"
    d.mkdir(parents=True)
    (d / "state.json").write_text(json.dumps({"company": "Coinora", "role": "AI Engineer",
                                              "url": "https://www.linkedin.com/jobs/view/4400000001/"}))
    searching["linkedin"] = [found("4400000001", "AI Engineer (Remote)", "Coinora Teknoloji"),
                             found("7", "AI Engineer", "Coinora")]
    R.check(read_new=False)
    ps = R.load_store()["postings"]
    assert ps["linkedin:search:4400000001"]["app"] == "coinora/2026-10-06-ai-engineer"
    assert "linkedin:search:7" not in ps                                  # the same job again
    assert R.unread(R.load_store(), R.load_watch()) == []


def test_a_search_posting_closes_on_its_own_page_or_with_age_never_by_absence(searching, monkeypatch):
    seen = []
    monkeypatch.setattr(T, "assess", read_as({}, seen))
    searching["linkedin"] = [found("999", "Backend Developer", "Gone Co"),
                             found("8", "Frontend Developer", "Old Co", posted="2026-01-02"),
                             found("9", "iOS Developer", "Here Co")]
    R.check()
    ps = R.load_store()["postings"]
    assert ps["linkedin:search:999"]["open"] is False and not ps["linkedin:search:999"].get("read")
    assert ps["linkedin:search:8"]["open"] is False                     # posted long ago, never read
    assert seen == ["iOS Developer"]
    searching["linkedin"] = []
    R.check()
    assert R.load_store()["postings"]["linkedin:search:9"]["open"] is True


def test_a_throttled_search_is_reported_and_the_boards_still_checked(searching, monkeypatch):
    monkeypatch.setattr(T, "assess", read_as({}))
    searching["linkedin"] = B.Throttled("LinkedIn asked for a pause")
    out = R.check()
    assert out["failed"] == ["LinkedIn (LinkedIn asked for a pause)"]
    st = R.load_store()
    assert st["boards"]["linkedin:search"]["ok"] is False and st["boards"]["lever:acme"]["ok"] is True
    assert "linkedin" not in st.get("searched", {})        # so the next check looks back as far again


def test_new_grad_roles_and_roles_where_you_live_are_read_first(searching, monkeypatch):
    searching["linkedin"] = [found("1", "Software Engineer", "A", posted="2026-10-10", location="Ankara, Türkiye"),
                             found("2", "Software Engineer", "B", posted="2026-10-09"),
                             found("3", "Software Engineer (New Grad)", "C", posted="2026-10-01",
                                   location="Izmir, Türkiye"),
                             found("4", "Software Engineer", "D", posted="2026-10-08", location="Türkiye")]
    R.check(read_new=False)
    assert R.unread(R.load_store(), R.load_watch()) == [
        "linkedin:search:3", "linkedin:search:2", "linkedin:search:4", "linkedin:search:1"]


def test_searches_alone_are_enough_for_a_check(searching, monkeypatch):
    monkeypatch.setattr(T, "assess", read_as({}))
    w = R.load_watch()
    R.save_watch({**w, "boards": []})
    searching["workable-search"] = [found("w1", "Data Scientist", "Rapsodo", text="Models.")]
    assert R.check()["new"] == 1
    assert R.listing()["where"] == "Turkey"


def test_drafting_the_best_new_fits_makes_one_application_each_and_reports_what_failed(client, radar, monkeypatch):
    from tests.test_app import BANK, _small, _tailored
    monkeypatch.setattr(T, "assess", read_as({}))
    radar.live[("lever", "acme")] = [posting("1", "Software Engineer", text="We need Go."),
                                     posting("2", "Backend Engineer", text="We need Rust."),
                                     posting("3", "Data Engineer", text="Spark.")]
    R.check()
    calls = []

    def fake_tailor(jd, **k):
        calls.append(jd.splitlines()[0])
        if jd.startswith("Data Engineer"):
            raise RuntimeError("the model is down")
        return _tailored(_small(BANK))
    monkeypatch.setattr(T, "tailor", fake_tailor)
    r = client.post("/api/radar/draft", json={"keys": ["lever:acme:1", "lever:acme:2", "lever:acme:3",
                                                       "lever:acme:1", "lever:acme:404"]}).json()
    assert sorted(set(calls)) == ["Backend Engineer", "Data Engineer", "Software Engineer"]   # 404 and repeat skipped
    assert len(r["summary"]["drafted"]) == 2 and len(r["summary"]["failed"]) == 1
    ps = R.load_store()["postings"]
    assert ps["lever:acme:1"]["app"].startswith("acme/") and ps["lever:acme:2"]["app"].startswith("acme/")
    assert ps["lever:acme:3"]["app"] == ""
    # what is already drafted is never drafted again
    calls.clear()
    client.post("/api/radar/draft", json={"keys": ["lever:acme:1"]})
    assert calls == []


def test_a_draft_that_dies_unexpectedly_is_reported_not_a_500_for_the_batch(client, radar, monkeypatch):
    radar.live[("lever", "acme")] = [posting("1", "Software Engineer", text="We need Go."),
                                     posting("2", "Backend Engineer", text="We need Rust.")]
    monkeypatch.setattr(T, "assess", read_as({}))
    R.check()
    real = A.create_application

    def flaky(company, role, *a, **k):
        if role == "Backend Engineer":
            raise OSError("disk full")
        return real(company, role, *a, **k)
    monkeypatch.setattr(A, "create_application", flaky)
    from tests.test_app import BANK, _small, _tailored
    monkeypatch.setattr(T, "tailor", lambda *a, **k: _tailored(_small(BANK)))
    r = client.post("/api/radar/draft", json={"keys": ["lever:acme:1", "lever:acme:2"]})
    assert r.status_code == 200
    assert len(r.json()["summary"]["drafted"]) == 1
    assert "disk full" in r.json()["summary"]["failed"][0]


def test_istanbul_only_still_reads_a_search_posting_that_names_only_the_country(searching, monkeypatch):
    w = R.load_watch()
    R.save_watch({**w, "filters": {**w["filters"], "locations": ["istanbul", "remote"]}})
    searching["linkedin"] = [found("1", "Software Engineer", "A", location="Türkiye"),
                             found("2", "Software Engineer", "B", location="Ankara, Türkiye"),
                             found("3", "Software Engineer", "C", location="Sarıyer, İstanbul, Türkiye")]
    R.check(read_new=False)
    ps = R.load_store()["postings"]
    assert ps["linkedin:search:1"]["set_aside"] == ""
    assert ps["linkedin:search:2"]["set_aside"] == "in Ankara, Türkiye"
    assert ps["linkedin:search:3"]["set_aside"] == ""


def test_reposting_sites_are_set_aside_and_agencies_read_after_employers(searching):
    searching["linkedin"] = [found("1", "Software Engineer", "Jobgether"),
                             found("2", "Data Scientist | Remote", "Crossing Hurdles"),
                             found("3", "Software Engineer", "Randstad Türkiye"),
                             found("4", "Software Engineer", "payora")]
    R.check(read_new=False)
    ps = R.load_store()["postings"]
    assert ps["linkedin:search:1"]["set_aside"] == ps["linkedin:search:2"]["set_aside"] \
        == "a reposting site or gig platform, not the employer"
    assert ps["linkedin:search:3"]["agency"] is True and ps["linkedin:search:4"]["agency"] is False
    assert R.unread(R.load_store(), R.load_watch()) == ["linkedin:search:4", "linkedin:search:3"]


def test_a_repost_read_before_its_site_was_known_still_leaves_what_is_worth_a_look(searching, monkeypatch):
    monkeypatch.setattr(T, "assess", read_as({}))
    monkeypatch.setattr(R, "NOT_EMPLOYERS", [])
    searching["linkedin"] = [found("1", "Software Engineer", "Jobgether")]
    R.check()
    assert R.load_store()["postings"]["linkedin:search:1"]["read"]
    monkeypatch.setattr(R, "NOT_EMPLOYERS", ["jobgether"])
    R.save_watch(R.load_watch())                       # filters apply again on save
    assert R.load_store()["postings"]["linkedin:search:1"]["not_employer"] is True


# ---------- robustness: the store, a failed check, a cut-short search ----------

def test_the_store_lock_holds_against_another_process(radar):
    import fcntl
    held = open(R.RADAR / ".lock", "a")        # what the timer's process holds while it writes
    fcntl.flock(held, fcntl.LOCK_EX)
    done = threading.Event()
    t = threading.Thread(target=lambda: (R.update(lambda s: None), done.set()))
    t.start()
    assert not done.wait(0.3)
    fcntl.flock(held, fcntl.LOCK_UN)
    assert done.wait(5)
    t.join()
    held.close()


def test_a_torn_store_falls_back_to_the_last_good_copy_and_writes_leave_no_temp_files(radar, caplog):
    radar.live[("lever", "acme")] = [posting("1", "Software Engineer")]
    R.check(read_new=False)
    R.update(lambda s: s.update(opened="x"))             # a second write, so a .bak of the first exists
    p = R.RADAR / "postings.json"
    assert json.loads((R.RADAR / "postings.json.bak").read_text())["postings"]
    p.write_text('{"postings": {"lever:ac')              # half a write
    with caplog.at_level("WARNING"):
        s = R.load_store()
    assert "lever:acme:1" in s["postings"] and "postings.json.bak" in caplog.text
    R.update(lambda s: s.update(opened="y"))             # heals the main file, keeps the good .bak
    assert json.loads(p.read_text())["opened"] == "y" and "lever:acme:1" in json.loads(p.read_text())["postings"]
    assert json.loads((R.RADAR / "postings.json.bak").read_text())["opened"] == ""   # not replaced by the torn file
    assert not list(R.RADAR.glob("*.tmp"))
    p.write_text("{")
    (R.RADAR / "postings.json.bak").write_text("{")
    with pytest.raises(ValueError):                      # nothing good to fall back to: say so
        R.load_store()


def test_a_check_where_every_source_failed_is_not_a_check(searching, radar, monkeypatch):
    monkeypatch.setattr(T, "assess", read_as({}))
    radar.live[("lever", "acme")] = [posting("1", "Software Engineer")]
    R.check(read_new=False)
    before = R.load_store()["checked"]
    assert before
    radar.live[("lever", "acme")] = B.BoardError("could not reach the board (Temporary failure in name resolution)")
    searching["linkedin"] = B.BoardError("could not reach LinkedIn")

    def down(location):
        raise B.BoardError("could not reach the board")
    monkeypatch.setattr(B, "workable_search", down)
    monkeypatch.setattr(R, "recheck", lambda emit=None: pytest.fail("rechecked with no network"))
    monkeypatch.setattr(R, "read", lambda *a, **k: pytest.fail("read with no network"))
    out = R.check()
    assert out["all_failed"] and len(out["failed"]) == 3 and out["new"] == 0
    st = R.load_store()
    assert st["checked"] == before                               # the page still says when it last worked
    assert st["boards"]["lever:acme"]["ok"] is False             # but says what failed
    assert st["postings"]["lever:acme:1"]["open"] is True        # and closes nothing
    with pytest.raises(SystemExit) as e:                         # non-zero, so the timer retries
        R.main(["--no-read"])
    assert e.value.code == 1


def test_recheck_gives_up_after_three_failures_in_a_row(radar, monkeypatch):
    fit = {"at": "2026-10-07", "summary": "", "pay": "", "requirements": [], "fit": {"headline": "Strong fit"}}
    R.update(lambda s: s["postings"].update({
        f"linkedin:{n}": {"ats": "linkedin", "board": "search", "id": str(n), "open": True,
                          "dismissed": False, "read": fit} for n in range(6)}))
    asked = []

    def down(jid):
        asked.append(jid)
        raise B.BoardError("could not reach LinkedIn (timed out)")
    monkeypatch.setattr(B, "linkedin_details", down)
    assert R.recheck() == 0
    assert len(asked) == 3
    asked.clear()

    def flaky(jid):                                              # a success in between starts the count over
        asked.append(jid)
        if len(asked) % 3 == 0:
            return {"text": "", "seniority": "", "closed": False, "applicants": ""}
        raise B.BoardError("timed out")
    monkeypatch.setattr(B, "linkedin_details", flaky)
    R.recheck()
    assert len(asked) == 6


def test_a_search_cut_short_keeps_its_cursor_so_the_dropped_keywords_are_asked_again(searching, monkeypatch):
    answers = [([found("1", "Backend Engineer", "payora")], "LinkedIn asked for a pause (too many requests)"),
               ([found("2", "Data Engineer", "Marti")], "")]
    monkeypatch.setattr(B, "linkedin_search", lambda keywords, location, days=1, pages=10: answers.pop(0))
    assert R.check(read_new=False)["new"] == 1                   # what it did find is still filed
    assert "linkedin" not in R.load_store()["searched"]
    assert R.check(read_new=False)["new"] == 1
    assert "linkedin" in R.load_store()["searched"]


def test_a_repost_of_a_closed_posting_that_was_read_inherits_the_read_instead_of_paying_again(searching, monkeypatch):
    seen = []
    monkeypatch.setattr(T, "assess", read_as({}, seen))
    searching["linkedin"] = [found("1", "Backend Engineer", "payora")]
    R.check()
    R.update(lambda s: s["postings"]["linkedin:search:1"].update(open=False, closed="2026-10-20"))
    searching["linkedin"] = [found("2", "Backend Engineer", "payora"), found("3", "Data Engineer", "Marti")]
    assert R.check()["read"] == 1                                # Marti's only
    ps = R.load_store()["postings"]
    assert seen == ["Backend Engineer", "Data Engineer"]
    assert ps["linkedin:search:2"]["read"] == ps["linkedin:search:1"]["read"]
    assert ps["linkedin:search:2"]["reposted"] == "linkedin:search:1" and ps["linkedin:search:2"]["open"]
    assert "linkedin:search:2" not in R.unread(R.load_store(), R.load_watch())


def test_the_install_script_gives_the_service_a_timeout_and_a_retry(tmp_path, monkeypatch):
    import shutil
    import subprocess
    from pathlib import Path
    script = Path(__file__).parent.parent / "scripts" / "install-radar-timer.sh"
    (tmp_path / "scripts").mkdir()
    shutil.copy(script, tmp_path / "scripts" / script.name)
    (tmp_path / "radar").mkdir()
    (tmp_path / "radar" / "watch.yaml").write_text("boards: []\n")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for name in ("uv", "systemctl"):                             # nothing is installed or started
        (bin_ / name).write_text("#!/bin/sh\nexit 0\n")
        (bin_ / name).chmod(0o755)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PATH", f"{bin_}:/usr/bin:/bin")
    subprocess.run(["bash", str(tmp_path / "scripts" / script.name)], check=True, capture_output=True)
    unit = (tmp_path / "home" / ".config" / "systemd" / "user" / "aligncv-radar.service").read_text()
    for line in ("TimeoutStartSec=20min", "Restart=on-failure", "RestartSec=10min",
                 "StartLimitBurst=3", "StartLimitIntervalSec=3h"):
        assert line in unit.splitlines()
    assert unit.index("StartLimitBurst") < unit.index("[Service]")        # these two belong to [Unit]
