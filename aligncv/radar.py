"""The Radar: which of the jobs posted right now are worth a resume.

Files, like everything else here. radar/watch.yaml says which boards to check, what to search
for and how to filter it all; radar/postings.json holds every posting seen and what was made of
it. Both stay on this machine, gitignored beside applications/: a list of where you are looking
is as private as a list of where you applied.

Two kinds of source. Watched boards are companies you named, checked in full every time, so a
posting gone from one is closed. Searches (LinkedIn's public job search and Workable's) find
companies you never named: they ask for what was posted since the last check, so a posting is
never closed for being absent from one, only when its own page says it is.

A check is three steps, and only the last costs money:
  1. fetch every watched board and search        boards.fetch, boards.linkedin_search, ...
  2. set aside what the filters rule out          boards.set_aside
  3. read what is left against the bank           tailor.assess, about a cent each, capped per check

    uv run python -m aligncv.radar            check, read what is new, print what is worth a look
    uv run python -m aligncv.radar --no-read  check the boards only
    uv run python -m aligncv.radar --notify   and say so on the desktop when something turns up, and
                                              on the phone for a Strong or Good fit (see push)
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import logging
import os
import re
import shutil
import socket
import statistics
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import yaml

from aligncv import boards as B
from aligncv import tailor as T
from aligncv.render import ROOT, load_bank

log = logging.getLogger(__name__)

RADAR = ROOT / "radar"
APPS = ROOT / "applications"
READ_AT_ONCE = 4
REPOST_READ_DAYS = 60   # a repost of a job read this recently gets that read, not a new one

# Where there is nothing in watch.yaml yet. Titles are matched as whole words, so "ai" is not
# found inside "retail" and "intern" is not found inside "internal".
DEFAULT_FILTERS = {
    "titles": ["engineer", "developer", "software", "data", "ai", "ml", "machine learning",
               "scientist", "research", "researcher", "quant", "quantitative", "analytics",
               "yazılım", "mühendis", "mühendisi", "geliştirici", "veri", "yapay zeka", "bilimci"],
    "exclude": ["senior", "sr", "staff", "principal", "lead", "head", "director", "manager",
                "intern", "internship", "kıdemli", "stajyer", "staj", "yönetici", "müdür",
                "müdürü", "lider", "lideri"],
    "locations": [],
}
DEFAULT_READS = 20

# A search covers every employer in the country, factories and banks included, where a watched
# board is a company you chose. "engineer" alone lets in mechanical, field and quality engineers,
# so a search result must also name software work. Turkish titles are here because half the
# postings in Turkey use them: "Yazılım Mühendisi", "Veri Bilimci".
DEFAULT_DISCOVER = {
    "linkedin": False,               # off: its User Agreement forbids automated access
    "workable": True,
    "location": "",                 # empty: the country from profile.location
    # New grad first: a search that is cut short (429s and read timeouts cut 5 of 16 real runs)
    # drops the keywords at the end, and this is the one that finds the roles being looked for.
    "keywords": ["new grad", "software engineer", "developer", "yazılım", "data scientist",
                 "machine learning"],
    "titles": ["software", "developer", "programmer", "backend", "back-end", "frontend",
               "front-end", "full stack", "full-stack", "fullstack", "machine learning", "ml",
               "ai", "llm", "nlp", "computer vision", "data scientist", "data engineer",
               "data analyst", "analytics engineer", "research engineer", "game developer",
               "unity", "mobile", "ios", "android", "flutter", "devops", "cloud", "sre",
               "platform engineer", "qa", "test automation", ".net", "java", "python", "golang",
               "react", "node", "yazilim", "gelistirici", "programci", "veri", "yapay zeka",
               "bilgisayar muhendisi"],
}
# Words that make a search title not yours, on top of the watchlist's own exclusions.
# The AI-trainer gigs (Mindrift, Alignerr, Outlier) say "AI" in every title and are piecework.
DISCOVER_EXCLUDE = ["chief", "cto", "vp", "founder", "co-founder", "cofounder", "kidemli", "stajyer", "stajyeri", "staj", "yonetici",
                    "mudur", "muduru", "lider", "lideri", "architect", "mimar", "mimari", "sales",
                    "satis", "trainer", "training", "tutor", "freelance", "physician", "pazarlama"]
# Not employers. Reposting sites copy other companies' jobs under their own name, and gig
# platforms post hourly AI-review piecework as "Data Analyst". Found in the first search: an
# audit of its reads marked every one of these as not a real application.
NOT_EMPLOYERS = ["jobgether", "crossing hurdles", "alignerr", "mindrift", "outlier", "hiredbuddy",
                 "jobs via dice", "remotehunter", "turing"]
# Agencies hiring for someone they will not name. A real job, but a step removed: shown as such
# and read after postings from the employer itself.
AGENCIES = ["randstad", "adecco", "manpower", "kelly services", "hays", "michael page", "mento hr",
            "pentanom", "recruitment", "insan kaynaklari", "consulting group",
            "confidential", "gizli"]

# How far back the first search looks, and the most any search looks back.
FIRST_LOOK_DAYS = 7
# A search posting nobody has read in this long has almost certainly been filled or pulled.
SEARCH_EXPIRES_DAYS = 45
# Titles that say the role is for someone starting out are read before the rest.
STARTING_OUT = ["new grad", "graduate", "junior", "jr", "entry", "entry level", "associate",
                "yeni mezun", "genc yetenek", "mt", "management trainee", "early career"]

WATCH_HEADER = """\
# What the Radar checks. Edited from the Radar's watchlist in the app, or by hand.
# boards: one per company board. ats is one of: greenhouse, lever, ashby, workable,
#   smartrecruiters, recruitee. board is the name in the board's own link.
# filters: free, applied before anything costs money. A posting's title must contain one of
#   `titles` (empty: any title) and none of `exclude`, and its location one of `locations`
#   (empty: anywhere). Whole words, case and accents ignored.
# discover: searches across every company, not only the boards above. linkedin and workable
#   turn each search on or off; location is where to search (empty: your profile's country);
#   keywords are what LinkedIn is asked for. A search result must also have one of `titles` in
#   its title, because a search reaches factories and banks as well as software companies.
# reads_per_check: the most postings one check reads against your content, new-grad roles first,
#   then newest.
"""

_store_lock = threading.RLock()
_check_lock = threading.Lock()


def now() -> str:
    # Microseconds, so "read since this check began" cannot catch a read from the check before it
    # that landed in the same second. Still sorts as text against older second-precision stamps.
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _write(path: Path, text: str, *, keep_backup: bool = False) -> None:
    """Write through a temp file of its own beside the target, flushed to disk before it replaces
    the target. One fixed ".tmp" name let two processes (the timer's check and the app) write it at
    once and install a half-written file. With keep_backup, the file being replaced stays on as
    ".bak", so one bad write never costs the whole store. The caller vouches that it is good."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if keep_backup and path.exists():
        # A hard link, not a copy: the store is 8 MB and a check writes it dozens of times.
        link = path.with_suffix(path.suffix + ".bak.tmp")
        with contextlib.suppress(FileNotFoundError):
            link.unlink()
        os.link(path, link)
        os.replace(link, path.with_suffix(path.suffix + ".bak"))
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


# ---------- the watchlist ----------

def default_locations(bank: dict) -> list[str]:
    """Where the profile says you are, plus remote: "Istanbul, Turkey" -> istanbul, turkey, remote."""
    place = ((bank.get("profile") or {}).get("location") or "")
    words = [w.strip() for w in place.split(",") if w.strip()]
    return [B.fold(w) for w in words] + ["remote"] if words else []


def load_watch() -> dict:
    p = RADAR / "watch.yaml"
    w = (yaml.safe_load(p.read_text(encoding="utf-8")) or {}) if p.exists() else {}
    filters = {**DEFAULT_FILTERS, **(w.get("filters") or {})}
    if not p.exists():
        try:
            filters["locations"] = default_locations(load_bank())
        except (OSError, ValueError):
            pass
    return {"boards": w.get("boards") or [], "filters": filters,
            "discover": {**DEFAULT_DISCOVER, **(w.get("discover") or {})},
            "reads_per_check": int(w.get("reads_per_check") or DEFAULT_READS)}


def clean_watch(w: dict) -> dict:
    """The watchlist as it will be saved, or ValueError naming what is wrong with it."""
    boards, seen = [], set()
    for b in w.get("boards") or []:
        company = str(b.get("company") or "").strip()
        ats, board = str(b.get("ats") or ""), str(b.get("board") or "").strip()
        if ats not in B.ATS:
            raise ValueError(f"{ats!r} is not a job board system AlignCV reads")
        if not B.BOARD.match(board):
            raise ValueError(f"{board!r} is not a board name")
        if not company:
            raise ValueError(f"the {B.LABEL[ats]} board {board!r} needs a company name")
        if (ats, board) not in seen:
            seen.add((ats, board))
            boards.append({"company": company, "ats": ats, "board": board})
    f = w.get("filters") or {}
    words = lambda k: [str(x).strip() for x in f.get(k) or [] if str(x).strip()]
    reads = int(w.get("reads_per_check") or DEFAULT_READS)
    if not 0 <= reads <= 200:
        raise ValueError("reads_per_check must be between 0 and 200")
    d = {**DEFAULT_DISCOVER, **(w.get("discover") or {})}
    terms = lambda k: [str(x).strip() for x in d.get(k) or [] if str(x).strip()]
    return {"boards": boards,
            "filters": {"titles": words("titles"), "exclude": words("exclude"),
                        "locations": words("locations")},
            "discover": {"linkedin": bool(d.get("linkedin")), "workable": bool(d.get("workable")),
                         "location": str(d.get("location") or "").strip(),
                         "keywords": terms("keywords"), "titles": terms("titles")},
            "reads_per_check": reads}


def save_watch(w: dict) -> dict:
    w = clean_watch(w)
    _write(RADAR / "watch.yaml", WATCH_HEADER + yaml.safe_dump(w, allow_unicode=True, sort_keys=False))
    # New filters apply at once to everything not yet read, not only from the next check.
    update(lambda s: _apply_filters(s, w))
    return w


def _watched(w: dict) -> set[tuple[str, str]]:
    return {(b["ats"], b["board"]) for b in w["boards"]}


def _shown(r: dict, watched: set) -> bool:
    """Whether a stored posting belongs on the Radar: from a board still watched, or found by a
    search. A board taken off the watchlist takes its postings with it."""
    return r["ats"] in B.SEARCHES or (r["ats"], r["board"]) in watched


def search_location(w: dict) -> str:
    """Where searches look: watch.yaml's discover.location, else the last part of profile.location
    ("Istanbul, Turkey" -> "Turkey"), since a country finds the remote and other-city jobs a city
    would miss."""
    if w["discover"].get("location"):
        return w["discover"]["location"]
    try:
        place = ((load_bank().get("profile") or {}).get("location") or "")
    except (OSError, ValueError):
        place = ""
    parts = [x.strip() for x in place.split(",") if x.strip()]
    return parts[-1] if parts else ""


def same_job(company: str, title: str) -> str:
    """One key for one job wherever it is posted: LinkedIn's "Peak" and the Lever board's
    "Peak" with the same title are the same opening."""
    c = B.fold(company)
    c = re.sub(r"\b(inc|ltd|llc|gmbh|a\.?s|corp|co|sti|san|tic|teknoloji|technologies|games|studios?)\b\.?", " ", c)
    t = re.sub(r"\(.*?\)", " ", B.fold(title))
    return re.sub(r"[^a-z0-9]+", "", c) + "|" + re.sub(r"[^a-z0-9]+", "", t)


def applied() -> dict[str, str]:
    """Every application's link and (company, role), each mapped to the application, so a search
    never offers a job you already have a draft for."""
    out = {}
    for f in sorted(APPS.glob("*/*/state.json")):
        try:
            st = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        app = f"{f.parent.parent.name}/{f.parent.name}"
        m = re.search(r"linkedin\.com/jobs/view/(?:[^/]*-)?(\d+)", st.get("url") or "")
        if m:
            out[f"linkedin:{m.group(1)}"] = app
        if st.get("company") and st.get("role"):
            out[same_job(st["company"], st["role"])] = app
    return out


def drafted() -> dict[str, str]:
    """Each application by its LinkedIn id and by company plus its whole title, for pointing a
    posting at the draft already made for it. The whole title, unlike same_job: Peak lists both
    "Software Engineer, Backend" and "Software Engineer, Backend (New Grad)", and a draft for the
    second is not one for the first."""
    out = {}
    for f in sorted(APPS.glob("*/*/state.json")):
        try:
            st = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        app = f"{f.parent.parent.name}/{f.parent.name}"
        m = re.search(r"linkedin\.com/jobs/view/(?:[^/]*-)?(\d+)", st.get("url") or "")
        if m:
            out[f"linkedin:{m.group(1)}"] = app
        if st.get("company") and st.get("role"):
            out[_whole_job(st["company"], st["role"])] = app
    return out


def _whole_job(company: str, title: str) -> str:
    return same_job(company, "") + re.sub(r"[^a-z0-9]+", "", B.fold(title))


def draft_for(r: dict, mine: dict[str, str]) -> str:
    """The application already made for this posting, or "". A draft made by pasting the
    posting, or from its LinkedIn copy, used to leave the board's copy offering "Tailor a
    résumé" again: Peak's new-grad backend role had a draft from 13 Sep and was offered anew."""
    if r.get("app"):
        return r["app"]
    if r.get("ats") == "linkedin" and f"linkedin:{r.get('id')}" in mine:
        return mine[f"linkedin:{r.get('id')}"]
    return mine.get(_whole_job(r.get("company") or "", r.get("title") or ""), "")


# ---------- the store ----------

_from_backup = False


def load_store() -> dict:
    global _from_backup
    p = RADAR / "postings.json"
    _from_backup = False
    try:
        s = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except ValueError as e:
        # A torn or damaged file: the copy from before the last write is at most one write old.
        bak = p.with_suffix(p.suffix + ".bak")
        try:
            s = json.loads(bak.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise e from None
        log.warning("radar/postings.json would not parse (%s); using postings.json.bak", e)
        _from_backup = True
    s.setdefault("checked", "")
    s.setdefault("opened", "")
    s.setdefault("boards", {})
    s.setdefault("postings", {})
    return s


_lock_depth = 0


@contextlib.contextmanager
def _store_guard():
    """The store's lock across threads and across processes. The timer's check is a process of
    its own beside the app, and a threading lock reaches only its own: flock on a file beside the
    store reaches both. Reentrant, because a second flock from this process would wait for the first."""
    global _lock_depth
    with _store_lock:
        if _lock_depth:
            yield
            return
        RADAR.mkdir(parents=True, exist_ok=True)
        with open(RADAR / ".lock", "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            _lock_depth += 1
            try:
                yield
            finally:
                _lock_depth -= 1
                fcntl.flock(f, fcntl.LOCK_UN)


def update(fn):
    """Load, change, save, under one lock. A check reads for a minute while you dismiss
    postings in the page, and both write this file, so each write starts from what is on disk
    rather than from a copy one of them took a minute ago."""
    with _store_guard():
        s = load_store()
        out = fn(s)
        # The file just parsed, so it can become the backup; a damaged one never replaces it.
        _write(RADAR / "postings.json", json.dumps(s, indent=1, ensure_ascii=False),
               keep_backup=not _from_backup)
        return out


# What a country is also called, so a posting placed in "Türkiye" is known to be in Turkey.
COUNTRY_NAMES = {"turkey": ["turkey", "turkiye", "turkiye cumhuriyeti"]}


def _country_only(w: dict):
    """Whether a location names only the country searched ("Türkiye", "Greater Turkey"), which
    says no more about the city than a blank does: LinkedIn shows remote and unplaced roles so."""
    names = COUNTRY_NAMES.get(B.fold(search_location(w)), [B.fold(search_location(w))])
    names = [n for n in names if n]

    def only(loc: str) -> bool:
        rest = B.fold(loc)
        if not names or not any(B._has(rest, n) for n in names):
            return False
        for n in sorted(names, key=len, reverse=True):
            rest = re.sub(rf"(?<![a-z]){re.escape(n)}(?![a-z])", " ", rest)
        return not re.search(r"[a-z]", re.sub(r"\bgreater\b", " ", rest))
    return only


def _apply_filters(s: dict, w: dict) -> None:
    only = _country_only(w)
    for rec in s["postings"].values():
        # Read or not: a repost read before the site was known for it is still not a job to
        # apply to, and the page moves it out of what is worth a look.
        rec["not_employer"] = rec["ats"] in B.SEARCHES and not_employer(rec)
        if not rec.get("read"):
            # Filtered as if unplaced, so "Istanbul and remote" does not rule out a role that
            # names only the country. The read still sees the location as the posting gives it.
            where = "" if rec["ats"] in B.SEARCHES and only(rec.get("location") or "") else rec.get("location")
            rec["set_aside"] = B.set_aside({**rec, "location": where}, w["filters"])
            if not rec["set_aside"] and rec["ats"] in B.SEARCHES:
                rec["set_aside"] = _search_aside(rec, w)


def via_agency(rec: dict) -> bool:
    company = B.fold(rec.get("company") or "")
    return rec["ats"] in B.SEARCHES and any(B._has(company, a) for a in AGENCIES)


def not_employer(rec: dict) -> bool:
    company = B.fold(rec.get("company") or "")
    return any(B._has(company, n) for n in NOT_EMPLOYERS)


def _search_aside(rec: dict, w: dict) -> str:
    if not_employer(rec):
        return "a reposting site or gig platform, not the employer"
    title = B.fold(rec.get("title", ""))
    wanted = w["discover"].get("titles") or []
    if wanted and not any(B._has(title, t) for t in wanted):
        return "not software work"
    unwanted = next((t for t in DISCOVER_EXCLUDE if B._has(title, t)), None)
    if unwanted:
        return f"“{unwanted}” in the title"
    return ""


def posting_text(rec: dict) -> str:
    """The posting as it is read, and as it is handed to a new application. The heading says
    where the job is, because a board's description often never does, and "where the applicant must
    be based" is a requirement the rules count."""
    where = " · ".join(x for x in (rec.get("company"), rec.get("location"),
                                   "Remote" if rec.get("remote") else "") if x)
    return f"{rec['title']}\n{where}\n\n{rec.get('text') or ''}".strip()


def unread(s: dict, w: dict) -> list[str]:
    """What a check would read next: open, through the filters, not read, not dismissed, not
    already an application. Newest first, so a cap drops the stale end."""
    watched = _watched(w)
    keys = [k for k, r in s["postings"].items()
            if _shown(r, watched) and r.get("open") and not r.get("set_aside")
            and not r.get("read") and not r.get("dismissed") and not r.get("app")]
    near = _near(w)
    return sorted(keys, key=lambda k: (starting_out(s["postings"][k]["title"]),
                                       near(s["postings"][k]),
                                       not via_agency(s["postings"][k]),
                                       s["postings"][k].get("posted") or "",
                                       s["postings"][k].get("first_seen") or ""), reverse=True)


def _near(w: dict):
    """Whether a posting is where you live, remote, or names no city at all. A search for a
    country finds Ankara and Izmir as well, which are read only after Istanbul."""
    try:
        place = ((load_bank().get("profile") or {}).get("location") or "")
    except (OSError, ValueError):
        place = ""
    parts = [B.fold(x).strip() for x in place.split(",") if x.strip()]
    city, country = (parts[0] if len(parts) > 1 else ""), (parts[-1] if parts else "")

    def near(r: dict) -> bool:
        if r["ats"] not in B.SEARCHES or not city:
            return True
        where = B.fold(r.get("location") or "")
        rest = re.sub(r"(turkiye|turkey|turkiye cumhuriyeti|greater)", " ", where)
        return (B._has(where, city) or r.get("remote") or B._has(where, "remote")
                or not re.search(r"[a-z]", rest) or B._has(where, country) and "," not in where)
    return near


def starting_out(title: str) -> bool:
    t = B.fold(title)
    return any(B._has(t, x) for x in STARTING_OUT)


# ---------- checking ----------

def fetch_all(w: dict, emit) -> dict:
    """Every watched board at once. A board that fails is reported, and its postings are left
    exactly as they were: a timeout is not a company taking its jobs down."""
    out = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        futures = {ex.submit(B.fetch, b["ats"], b["board"]): b for b in w["boards"]}
        for f in as_completed(futures):
            b = futures[f]
            try:
                found, err = f.result(), ""
            except B.BoardError as e:
                found, err = None, str(e)
            out[(b["ats"], b["board"])] = (b, found, err)
            emit(f"{b['company']}: " + (f"{len(found)} open on {B.LABEL[b['ats']]}"
                                        if found is not None else err))
    return out


def merge(s: dict, w: dict, fetched: dict) -> int:
    """Fold one round of fetches into the store; returns how many postings are new."""
    at, new = now(), 0
    for (ats, board), (b, found, err) in fetched.items():
        s["boards"][f"{ats}:{board}"] = {"ok": found is not None, "error": err,
                                         "jobs": len(found or []), "at": at}
        if found is None:
            continue
        live = set()
        for p in found:
            k = f"{ats}:{board}:{p['id']}"
            live.add(k)
            rec = s["postings"].get(k)
            if rec is None:
                rec = s["postings"][k] = {**p, "key": k, "first_seen": at, "dismissed": False, "app": ""}
                new += 1
            else:
                rec.update({f: p[f] for f in ("title", "location", "remote", "url", "posted")})
                if not rec.get("read") and p["text"]:
                    rec["text"] = p["text"]       # once read, keep the text the verdict came from
            rec.update(company=b["company"], last_seen=at, open=True, closed="")
        for k, rec in s["postings"].items():
            if (rec["ats"], rec["board"]) == (ats, board) and k not in live and rec.get("open"):
                rec.update(open=False, closed=at)
    _apply_filters(s, w)
    return new


def search_all(w: dict, s: dict, emit) -> dict:
    """Every search that is turned on, each looking back to just before the last one (a day of
    overlap, since LinkedIn dates by day), and a week the first time. Returns
    {source: (found or None, why it stopped or failed)}."""
    d = w["discover"]
    where = search_location(w)
    out = {}
    if not where:
        return out
    jobs = {}
    if d.get("linkedin") and d.get("keywords"):
        last = (s.get("searched") or {}).get("linkedin", "")
        days = FIRST_LOOK_DAYS
        if last:
            gone = (datetime.now(timezone.utc) - datetime.fromisoformat(last)).total_seconds() / 86400
            days = min(FIRST_LOOK_DAYS, int(gone) + 2)
        jobs["linkedin"] = lambda: B.linkedin_search(d["keywords"], where, days=days)
    if d.get("workable"):
        jobs["workable-search"] = lambda: (B.workable_search(where), "")
    with ThreadPoolExecutor(max_workers=2) as ex:
        futures = {ex.submit(fn): name for name, fn in jobs.items()}
        for f in as_completed(futures):
            name = futures[f]
            try:
                found, why = f.result()
            except B.BoardError as e:
                found, why = None, str(e)
            out[name] = (found, why)
            emit(f"{B.LABEL[name]} in {where}: " + (f"{len(found)} posted" if found is not None else why)
                 + (f" ({why})" if found is not None and why else ""))
    return out


def merge_searches(s: dict, w: dict, searched: dict) -> int:
    """File what the searches found; returns how many are new. A posting already on a watched
    board, already found by the other search, or already an application is not filed twice."""
    at, new = now(), 0
    mine = applied()
    open_jobs = {same_job(r.get("company") or "", r["title"]) for r in s["postings"].values()
                 if r.get("open")}
    # A closed posting that was read is still paid for. A repost of it gets that read rather than
    # a second one.
    # Only a recent read: a role reposted months later may have changed, and its old verdict with it.
    fresh = (datetime.now(timezone.utc) - timedelta(days=REPOST_READ_DAYS)).isoformat()
    read_before = {same_job(r.get("company") or "", r["title"]): r for r in s["postings"].values()
                   if not r.get("open") and r.get("read") and (r["read"].get("at") or "") >= fresh}
    s.setdefault("searched", {})
    for source, (found, why) in searched.items():
        s["boards"][f"{source}:search"] = {"ok": found is not None, "error": why or "",
                                           "jobs": len(found or []), "at": at}
        if found is None:
            continue
        # A search cut short by a throttle or a timeout looked at only its first keywords. Moving
        # the cursor on would drop the rest for good: 5 of 16 real runs were cut short.
        if not why:
            s["searched"][source] = at
        for p in found:
            k = f"{source}:search:{p['id']}"
            company = p.get("employer") or ""
            rec = s["postings"].get(k)
            if rec is not None:
                rec["last_seen"] = at
                continue
            job = same_job(company, p["title"])
            if job in open_jobs:
                continue
            app = mine.get(f"linkedin:{p['id']}" if source == "linkedin" else "") or mine.get(job, "")
            s["postings"][k] = {**p, "ats": source, "board": "search", "key": k, "company": company,
                                "agency": via_agency({"ats": source, "company": company}),
                                "first_seen": at, "last_seen": at, "open": True, "closed": "",
                                "dismissed": False, "app": app}
            old = read_before.get(job)
            if old:
                s["postings"][k].update(read=old["read"], text=p.get("text") or old.get("text") or "",
                                        dismissed=old.get("dismissed", False), reposted=old["key"],
                                        app=app or old.get("app") or "")
            open_jobs.add(job)
            new += 1
    expire = (datetime.now(timezone.utc).date().toordinal() - SEARCH_EXPIRES_DAYS)
    for rec in s["postings"].values():
        if rec["ats"] in B.SEARCHES and rec.get("open") and not rec.get("read") and rec.get("posted"):
            if datetime.fromisoformat(rec["posted"]).toordinal() < expire:
                rec.update(open=False, closed=at)
    _apply_filters(s, w)
    return new


def read(keys: list[str], *, provider: str | None = None, emit=lambda t: None) -> int:
    """Read these postings against the bank, a few at a time; returns how many were read.

    Each result is saved the moment it arrives, so a failure halfway keeps what was paid for.
    The first model failure stops the rest from starting, since the next one would almost
    always fail the same way (a key, a quota), and is raised once the ones in flight finish.
    """
    bank = load_bank()
    keys = list(dict.fromkeys(keys))
    stop, failure, done = threading.Event(), [], []
    count = len(keys)

    def one(n: int, k: str) -> None:
        if stop.is_set():
            return
        rec = load_store()["postings"].get(k)
        if rec is None:
            return
        emit(f"Reading {rec['title']} at {rec.get('company') or rec['board']} ({n} of {count})")
        try:
            if rec["ats"] == "linkedin" and not rec.get("text"):
                # Its page also says whether it still takes applications, and a closed one is
                # not worth a cent.
                page = B.linkedin_details(rec["id"])
                text = page["text"]
                extra = {"seniority": page["seniority"], "applicants": page["applicants"]}
                if page["closed"]:
                    update(lambda s: s["postings"][k].update(**extra, open=False, closed=now()))
                    return
                update(lambda s: s["postings"][k].update(**extra))
            else:
                text = rec.get("text") or B.details(rec)
        except B.BoardError as e:
            update(lambda s: s["postings"][k].update(error=f"Could not fetch the posting: {e}"))
            return
        if not text.strip():
            update(lambda s: s["postings"][k].update(error="The board gave no description to read."))
            return
        try:
            out = T.assess(posting_text({**rec, "text": text}), bank=bank, provider=provider)
        except Exception as e:
            stop.set()
            failure.append(e)
            return
        result = {"at": now(), "summary": out.summary, "pay": out.pay,
                  "requirements": [r.model_dump() for r in out.requirements],
                  "fit": T.fit_verdict(out.requirements, rec["title"])}
        update(lambda s: s["postings"][k].update(text=text, read=result, error=""))
        done.append(k)

    with ThreadPoolExecutor(max_workers=READ_AT_ONCE) as ex:
        for f in [ex.submit(one, n, k) for n, k in enumerate(keys, 1)]:
            f.result()
    if failure:
        raise failure[0]
    return len(done)


# A search leaving a posting out says nothing about it, so a LinkedIn posting's own page is the
# only thing that says it closed, and that page used to be fetched once, at the first read. The
# Northlab posting closed four days after it was read and still showed as an open Strong fit.
# Everything worth a look is fetched again each check, least recently checked first: no model
# call, one throttled request each.
RECHECK_AT_ONCE = 40


def recheck(emit=lambda t: None) -> int:
    """Close the LinkedIn postings worth a look whose page now says they are closed, and refresh
    the applicant count of the rest. Returns how many closed."""
    s = load_store()
    keys = sorted((k for k, r in s["postings"].items()
                   if r.get("ats") == "linkedin" and r.get("open") and not r.get("dismissed")
                   and (r.get("read") or {}).get("fit", {}).get("headline") in WORTH),
                  key=lambda k: s["postings"][k].get("rechecked") or "")[:RECHECK_AT_ONCE]
    if keys:
        emit(f"Checking whether {len(keys)} postings worth a look are still open")
    closed = failed = 0
    for k in keys:
        try:
            page = B.linkedin_details(s["postings"][k]["id"])
        except B.Throttled:
            break
        except B.BoardError:
            # With the network down every page waits out its 20 s timeout; three in a row is enough.
            failed += 1
            if failed >= 3:
                break
            continue
        failed = 0
        at = now()
        if page["closed"]:
            # A closed page's applicant line is a placeholder, so the last real count stays.
            update(lambda st: st["postings"][k].update(open=False, closed=at, rechecked=at))
            closed += 1
        else:
            extra = {"applicants": page["applicants"]} if page["applicants"] else {}
            update(lambda st: st["postings"][k].update(**extra, rechecked=at))
    return closed


def check(*, provider: str | None = None, emit=lambda t: None, read_new: bool = True) -> dict:
    """Fetch every board, file what is new, and read up to the per-check cap of it."""
    if not _check_lock.acquire(blocking=False):
        raise RuntimeError("A check is already running.")
    try:
        w = load_watch()
        searching = w["discover"].get("linkedin") or w["discover"].get("workable")
        if not w["boards"] and not searching:
            return {"new": 0, "read": 0, "unread": 0, "closed": 0, "failed": []}
        n_boards = len(w["boards"])
        emit(f"Checking {n_boards} {'board' if n_boards == 1 else 'boards'}"
             + (f" and searching {search_location(w) or 'nowhere (no location in your profile)'}"
                if searching else ""))
        with ThreadPoolExecutor(max_workers=2) as ex:
            boards_f = ex.submit(fetch_all, w, emit)
            search_f = ex.submit(search_all, w, load_store(), emit) if searching else None
            fetched, searched = boards_f.result(), (search_f.result() if search_f else {})
        # Every source failing (DNS not back after a wake) is not a check: "checked" stays as it
        # was, and the recheck below would spend a 20 s timeout on each LinkedIn page.
        failed_all = bool(fetched or searched) and all(
            found is None for _, found, _ in fetched.values()) and all(
            found is None for found, _ in searched.values())

        def file_found(s):
            n = merge(s, w, fetched) + merge_searches(s, w, searched)
            if not failed_all:
                s["checked"] = now()
            return n
        new = update(file_found)
        failures = ([f"{b['company']} ({err})" for b, found, err in fetched.values() if found is None]
                    + [f"{B.LABEL[src]} ({why})" for src, (found, why) in searched.items() if found is None])
        if failed_all:
            return {"new": 0, "read": 0, "unread": len(unread(load_store(), w)), "closed": 0,
                    "failed": failures, "all_failed": True}
        closed = recheck(emit) if w["discover"].get("linkedin") else 0
        mine = drafted()
        update(lambda s: [r.update(app=draft_for(r, mine)) for r in s["postings"].values() if not r.get("app")])
        queue = unread(load_store(), w)
        n = read(queue[:w["reads_per_check"]], provider=provider, emit=emit) if read_new else 0
        return {"new": new, "read": n, "unread": len(unread(load_store(), w)), "closed": closed,
                "failed": failures}
    finally:
        _check_lock.release()


# ---------- what the page and the terminal show ----------

WORTH = ("Strong fit", "Good fit", "Worth applying, with a caveat", "A stretch", "Not enough to judge")


def cost_per_read(call: str = "assess") -> float | None:
    """The median measured cost of one call of this kind (a read, or a draft's "tailor"), from
    usage.jsonl. None until one has been made: an estimate with nothing under it is a guess,
    and the page says so rather than show one."""
    if not T.USAGE_LOG.exists():
        return None
    costs = []
    for line in T.USAGE_LOG.read_text(encoding="utf-8").splitlines()[-2000:]:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("call") == call and row.get("usd") is not None:
            costs.append(row["usd"])
    return round(statistics.median(costs[-30:]), 4) if costs else None


def listing() -> dict:
    """Everything the Radar view draws, without the posting texts, which only a tailor needs."""
    w = load_watch()
    s = load_store()
    watched = _watched(w)
    mine = drafted()
    postings = [{**{k: v for k, v in r.items() if k != "text"}, "app": draft_for(r, mine)}
                for r in s["postings"].values() if _shown(r, watched)]
    return {"watch": w, "checked": s["checked"], "opened": s["opened"],
            "where": search_location(w),
            "companies": len({B.fold(r.get("company") or "") for r in postings
                              if r.get("open") and not r.get("set_aside")}),
            "boards": {k: v for k, v in s["boards"].items()
                       if tuple(k.split(":", 1)) in watched or k.split(":", 1)[0] in B.SEARCHES},
            "postings": postings, "unread": len(unread(s, w)), "cost_per_read": cost_per_read(),
            "cost_per_draft": cost_per_read("tailor"),
            "systems": [{"ats": a, "label": B.LABEL[a]} for a in B.ATS + B.SEARCHES]}


def summary_lines(s: dict | None = None) -> list[str]:
    s = s or load_store()
    w = load_watch()
    watched = _watched(w)
    rows = [r for r in s["postings"].values()
            if _shown(r, watched) and r.get("open") and r.get("read")
            and not r.get("dismissed") and not r.get("app")]
    worth = sorted((r for r in rows if r["read"]["fit"]["headline"] in WORTH),
                   key=lambda r: (WORTH.index(r["read"]["fit"]["headline"]), r.get("posted") or ""))
    lines = []
    for r in worth:
        f = r["read"]["fit"]
        lines.append(f"  {f['headline']:30} {r['title']} · {r['company']} · {r.get('location') or '-'}")
        if r["read"].get("pay"):
            lines.append(f"  {'':30} {r['read']['pay']}")
        lines.append(f"  {'':30} {r['url']}")
    return lines


def fresh_since(at: str) -> list[dict]:
    """Postings worth a look whose read landed at or after `at`: what one check turned up."""
    w = load_watch()
    watched = _watched(w)
    return sorted((r for r in load_store()["postings"].values()
                   if _shown(r, watched) and r.get("open") and not r.get("dismissed")
                   and not r.get("app") and r.get("read") and r["read"]["at"] >= at
                   and r["read"]["fit"]["headline"] in WORTH),
                  key=lambda r: WORTH.index(r["read"]["fit"]["headline"]))


def notify(found: list[dict]) -> bool:
    """A desktop notification naming what turned up. False when there is no notify-send, which
    is not an error: the terminal output says the same."""
    exe = shutil.which("notify-send")
    if not exe or not found:
        return False
    head = f"{len(found)} new {'posting' if len(found) == 1 else 'postings'} worth a look"
    lines = [f"{r['read']['fit']['headline']}: {r['title']} at {r['company']}" for r in found[:4]]
    if len(found) > 4:
        lines.append(f"and {len(found) - 4} more")
    try:
        subprocess.run([exe, "--app-name=AlignCV", "--icon=system-search", f"Radar: {head}",
                        "\n".join(lines) + "\n\nOpen AlignCV's Radar to read them."],
                       check=False, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return True


# A phone alert is for what is worth applying to today, not everything worth a look: a junior
# posting in Istanbul passes 200 applicants within one to three days (measured on the 11 Oct
# reads), so a Strong or Good fit found at ten is worth knowing about before evening.
ALERT = ("Strong fit", "Good fit")
NTFY = "https://ntfy.sh"


def push(found: list[dict], topic: str) -> int:
    """One phone notification per new Strong or Good fit, through ntfy (settings.json
    "phone_alerts_topic"; subscribe to the same topic in the ntfy app). Tapping it opens the
    posting. Returns how many went out; a failure is not an error, the desktop says the same."""
    best = [r for r in found if r["read"]["fit"]["headline"] in ALERT]
    sent = 0
    for r in best[:5]:
        body = f"{r['title']} at {r['company']}"
        if r.get("applicants"):
            body += f" · {r['applicants']}"
        if r["read"].get("pay"):
            body += f"\n{r['read']['pay']}"
        try:
            # Headers are latin-1 on the wire, so the Turkish title goes in the body.
            httpx.post(f"{NTFY}/{topic}", content=body.encode(), timeout=10,
                       headers={"Title": f"Radar: {r['read']['fit']['headline']}", "Click": r["url"],
                                "Tags": "briefcase", "Priority": "high"}).raise_for_status()
            sent += 1
        except httpx.HTTPError:
            break
    return sent


SETTINGS = ROOT / "settings.json"


def phone_topic() -> str:
    if not SETTINGS.exists():
        return ""
    return str(json.loads(SETTINGS.read_text(encoding="utf-8")).get("phone_alerts_topic") or "").strip()


def wait_for_network(host: str = "www.linkedin.com", tries: int = 24, pause: float = 5.0) -> bool:
    """True once a name resolves, trying for up to two minutes. The timer fires on wake, sometimes
    before DNS is back: on 12 Oct every board failed with "Temporary failure in name resolution"
    and the check was lost."""
    for i in range(tries):
        try:
            socket.getaddrinfo(host, 443)
            return True
        except OSError:
            if i + 1 < tries:
                time.sleep(pause)
    return False


def main(argv=None) -> None:
    import argparse
    ap = argparse.ArgumentParser(description="Check the Radar's boards from the terminal.")
    ap.add_argument("--no-read", action="store_true", help="fetch the boards but read nothing")
    ap.add_argument("--notify", action="store_true",
                    help="post a desktop notification when the check turns up something worth a look")
    a = ap.parse_args(argv)
    provider = (json.loads(SETTINGS.read_text(encoding="utf-8")).get("provider")
                if SETTINGS.exists() else None)
    if not wait_for_network():
        raise SystemExit("No network after two minutes, so nothing was checked.")
    started = now()
    r = check(provider=provider, emit=lambda t: print(f"  {t}", flush=True), read_new=not a.no_read)
    if a.notify:
        found = fresh_since(started)
        notify(found)
        if phone_topic():
            push(found, phone_topic())
    print(f"\n{r['new']} new, {r['read']} read, {r['unread']} still unread"
          + (f", {r['closed']} closed since the last check." if r.get("closed") else "."))
    if r["failed"]:
        print("Could not check: " + "; ".join(r["failed"]))
    lines = summary_lines()
    print("\nWorth a look:\n" + "\n".join(lines) if lines else "\nNothing open is worth a look yet.")
    if r.get("all_failed"):
        # A failing exit is what lets the timer's Restart=on-failure try again in ten minutes.
        raise SystemExit(1)


if __name__ == "__main__":
    main()
