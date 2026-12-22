"""Public job boards: every open posting a company lists, in one shape.

Each applicant tracking system publishes the board a company embeds on its careers page as plain
JSON, with no key and no account, because embedding it is what the endpoint is for.

Boards only list companies someone already named. Searches find the rest: Workable's job search
across every company on Workable, and LinkedIn's public job search, the one shown to visitors who
are not logged in. LinkedIn's is read without an account (so there is no account to lose), slowly,
and once it answers "too many requests" it is left alone until the next check.

A posting, whichever board it came from:

    {"ats", "board", "id", "title", "location", "remote", "url", "posted", "text", "employer"}

`employer` is the company as the board itself names it, and "" where the board never says. It is
how a guessed board gets checked before anyone watches it: a board called `peak` on Greenhouse
belongs to a physical therapy chain in Texas, not to Peak Games.
"""
from __future__ import annotations

import json
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from html import unescape
from html.parser import HTMLParser

UA = "AlignCV/0.1 (one person's job search)"
TIMEOUT = 20
ATS = ["greenhouse", "lever", "ashby", "workable", "smartrecruiters", "recruitee"]
LABEL = {"greenhouse": "Greenhouse", "lever": "Lever", "ashby": "Ashby", "workable": "Workable",
         "smartrecruiters": "SmartRecruiters", "recruitee": "Recruitee"}
# A board name lands in a URL path, and for Recruitee in a hostname, so nothing else gets through.
BOARD = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")


class BoardError(Exception):
    """A board that could not be read. Its postings are left as they were, never closed."""


def get_json(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise BoardError(f"the board answered {e.code}") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise BoardError(f"could not reach the board ({getattr(e, 'reason', e)})") from e
    except ValueError as e:
        raise BoardError("the board did not answer with JSON") from e


# ---------- text ----------

class _Text(HTMLParser):
    BLOCK = {"p", "div", "br", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "table",
             "section", "article", "header", "footer", "blockquote", "pre", "hr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.bullet = False

    def handle_starttag(self, tag, attrs):
        if tag in self.BLOCK or tag == "li":
            self.out.append("\n")
        if tag == "li":
            # The marker waits for the item's first words: boards wrap each item in a <p>, and
            # a marker written at <li> lands on a line of its own above the text.
            self.bullet = True

    def handle_endtag(self, tag):
        if tag in self.BLOCK or tag == "li":
            self.out.append("\n")
        if tag == "li":
            self.bullet = False                  # an empty item gets no marker at all

    def handle_data(self, data):
        if self.bullet and data.strip():
            self.out.append("- ")
            data = data.lstrip()
            self.bullet = False
        self.out.append(data)


def html_to_text(s: str) -> str:
    """Readable plain text: one paragraph per block, list items as "- " lines.

    The posting is read by a model and shown on the Posting tab as it was stored, so markup is
    noise in both places, and a wall of run-together paragraphs is worse.
    """
    if not s:
        return ""
    p = _Text()
    p.feed(s)
    p.close()
    lines = [re.sub(r"[ \t ]+", " ", ln).strip() for ln in "".join(p.out).splitlines()]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text)
    # A <p> inside each <li> leaves a blank line between items, which reads as separate lists.
    return re.sub(r"\n\n+(?=- )", "\n", text).strip()


def fold(s: str) -> str:
    """Lowercase without accents, so "İstanbul", "Istanbul" and "istanbul" are one word.

    Python lowercases "İ" to "i" plus a combining dot, and "ı" has no decomposition at all, so
    both are handled by hand rather than trusted to casefold().
    """
    s = (s or "").replace("İ", "I").replace("ı", "i")
    s = unicodedata.normalize("NFKD", s)
    return "".join(c for c in s if not unicodedata.combining(c)).casefold()


def _day(value) -> str:
    """An ISO day from whatever the board sends: an ISO string, "2024-10-14 13:54:28 UTC", or
    milliseconds since the epoch. "" when it sends nothing usable."""
    if isinstance(value, (int, float)) and value > 0:
        return datetime.fromtimestamp(value / 1000, tz=timezone.utc).date().isoformat()
    if isinstance(value, str) and re.match(r"\d{4}-\d{2}-\d{2}", value):
        return value[:10]
    return ""


def _join(*parts: str) -> str:
    return "\n\n".join(p.strip() for p in parts if p and p.strip())


def _q(board: str) -> str:
    if not BOARD.match(board or ""):
        raise BoardError(f"{board!r} is not a board name")
    return urllib.parse.quote(board, safe="")


# ---------- one adapter per system ----------

def greenhouse(board: str) -> list[dict]:
    data = get_json(f"https://boards-api.greenhouse.io/v1/boards/{_q(board)}/jobs?content=true")
    out = []
    for j in data.get("jobs") or []:
        loc = ((j.get("location") or {}).get("name") or "").strip()
        out.append({"id": str(j["id"]), "title": j.get("title", "").strip(), "location": loc,
                    "remote": "remote" in fold(loc), "url": j.get("absolute_url") or "",
                    "posted": _day(j.get("first_published") or j.get("updated_at")),
                    # content arrives HTML-escaped: unescape once to get the markup, then read it
                    "text": html_to_text(unescape(j.get("content") or "")),
                    "employer": j.get("company_name") or ""})
    return out


def lever(board: str) -> list[dict]:
    data = get_json(f"https://api.lever.co/v0/postings/{_q(board)}?mode=json")
    out = []
    for j in data if isinstance(data, list) else []:
        cats = j.get("categories") or {}
        locs = cats.get("allLocations") or ([cats["location"]] if cats.get("location") else [])
        lists = [f"{x.get('text', '')}\n{html_to_text(x.get('content') or '')}" for x in j.get("lists") or []]
        out.append({"id": j["id"], "title": (j.get("text") or "").strip(), "location": ", ".join(locs),
                    "remote": j.get("workplaceType") == "remote", "url": j.get("hostedUrl") or "",
                    "posted": _day(j.get("createdAt")),
                    "text": _join(j.get("descriptionPlain") or html_to_text(j.get("description") or ""),
                                  *lists,
                                  j.get("additionalPlain") or html_to_text(j.get("additional") or "")),
                    "employer": ""})
    return out


def ashby(board: str) -> list[dict]:
    data = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{_q(board)}?includeCompensation=false")
    out = []
    for j in data.get("jobs") or []:
        if j.get("isListed") is False:
            continue
        locs = [j.get("location")] + [s.get("location") for s in j.get("secondaryLocations") or []]
        # isRemote is set on hybrid roles too (Codeway's Barcelona office job carries it), so the
        # workplace type decides and the flag only stands in when there is no type at all.
        place = j.get("workplaceType") or ("Remote" if j.get("isRemote") else "")
        out.append({"id": j["id"], "title": (j.get("title") or "").strip(),
                    "location": ", ".join(x for x in locs if x), "remote": place == "Remote",
                    "url": j.get("jobUrl") or "", "posted": _day(j.get("publishedAt")),
                    "text": (j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml") or "")).strip(),
                    "employer": ""})
    return out


def workable(board: str) -> list[dict]:
    data = get_json(f"https://apply.workable.com/api/v1/widget/accounts/{_q(board)}?details=true")
    out = []
    for j in data.get("jobs") or []:
        places = [", ".join(x for x in (l.get("city"), l.get("country")) if x)
                  for l in j.get("locations") or [] if not l.get("hidden")]
        if not any(places):
            places = [", ".join(x for x in (j.get("city"), j.get("country")) if x)]
        out.append({"id": j["shortcode"], "title": (j.get("title") or "").strip(),
                    "location": "; ".join(p for p in places if p), "remote": bool(j.get("telecommuting")),
                    "url": j.get("url") or j.get("shortlink") or "",
                    "posted": _day(j.get("published_on") or j.get("created_at")),
                    "text": html_to_text(j.get("description") or ""), "employer": data.get("name") or ""})
    return out


def smartrecruiters(board: str) -> list[dict]:
    """The list carries no description. details() fetches it, only for postings worth reading."""
    out, offset = [], 0
    while True:
        data = get_json(f"https://api.smartrecruiters.com/v1/companies/{_q(board)}/postings"
                        f"?limit=100&offset={offset}")
        page = data.get("content") or []
        for j in page:
            loc = j.get("location") or {}
            place = loc.get("fullLocation") or ", ".join(x for x in (loc.get("city"), loc.get("country")) if x)
            out.append({"id": str(j["id"]), "title": (j.get("name") or "").strip(),
                        "location": re.sub(r"(,\s*)+", ", ", place).strip(", "),
                        "remote": bool(loc.get("remote")),
                        "url": f"https://jobs.smartrecruiters.com/{_q(board)}/{j['id']}",
                        "posted": _day(j.get("releasedDate")), "text": "",
                        "employer": (j.get("company") or {}).get("name") or ""})
        offset += len(page)
        # A thousand is more than any company here lists; past it, this is a runaway loop.
        if not page or offset >= (data.get("totalFound") or 0) or offset >= 1000:
            return out


def recruitee(board: str) -> list[dict]:
    data = get_json(f"https://{_q(board)}.recruitee.com/api/offers/")
    out = []
    for j in data.get("offers") or []:
        if j.get("status", "published") != "published":
            continue
        loc = j.get("location") or ", ".join(x for x in (j.get("city"), j.get("country")) if x)
        out.append({"id": str(j["id"]), "title": (j.get("title") or "").strip(), "location": loc,
                    "remote": bool(j.get("remote")), "url": j.get("careers_url") or "",
                    "posted": _day(j.get("published_at")),
                    "text": _join(html_to_text(j.get("description") or ""),
                                  html_to_text(j.get("requirements") or "")),
                    "employer": j.get("company_name") or ""})
    return out


# Words that boards put in the location field which are not places. Peak Games' Lever board puts
# "Full-time" there on every posting, which would set the whole board aside as being elsewhere.
NOT_PLACES = {"full-time", "full time", "fulltime", "part-time", "part time", "contract",
              "contractor", "permanent", "temporary", "new grad", "internship", "freelance"}


def _place(location: str) -> str:
    parts = [x.strip() for x in re.split(r"[,;]", location or "") if x.strip()]
    kept = [x for x in parts if fold(x) not in NOT_PLACES]
    return location if len(kept) == len(parts) else ", ".join(kept)


ADAPTERS = {"greenhouse": greenhouse, "lever": lever, "ashby": ashby, "workable": workable,
            "smartrecruiters": smartrecruiters, "recruitee": recruitee}


def fetch(ats: str, board: str) -> list[dict]:
    """Every open posting on one board, tagged with where it came from."""
    if ats not in ADAPTERS:
        raise BoardError(f"unknown job board system {ats!r}")
    try:
        found = ADAPTERS[ats](board)
    except (KeyError, TypeError, AttributeError) as e:
        # The JSON parsed but is not the shape this adapter was written against.
        raise BoardError(f"{LABEL[ats]} answered in a shape AlignCV does not recognise ({e})") from e
    return [{**p, "location": _place(p["location"]), "ats": ats, "board": board}
            for p in found if p["title"]]


def details(posting: dict) -> str:
    """The posting's full text, fetched when the list did not carry it (SmartRecruiters, LinkedIn)."""
    if not posting.get("text") and posting.get("ats") == "linkedin":
        return linkedin_details(posting["id"])["text"]
    if posting.get("text") or posting.get("ats") != "smartrecruiters":
        return posting.get("text") or ""
    d = get_json(f"https://api.smartrecruiters.com/v1/companies/{_q(posting['board'])}"
                 f"/postings/{urllib.parse.quote(posting['id'], safe='')}")
    sections = (d.get("jobAd") or {}).get("sections") or {}
    parts = []
    for name in ("companyDescription", "jobDescription", "qualifications", "additionalInformation"):
        s = sections.get(name) or {}
        if (s.get("text") or "").strip():
            parts.append(f"{s.get('title') or ''}\n{html_to_text(s['text'])}")
    return _join(*parts)


# ---------- searches: postings from companies nobody named ----------

SEARCHES = ["linkedin", "workable-search"]
LABEL.update({"linkedin": "LinkedIn", "workable-search": "Workable search"})
# A browser's User-Agent: LinkedIn serves its guest pages to browsers and answers others with 999.
BROWSER = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Safari/537.36"
LINKEDIN_GAP = 1.5          # seconds between two LinkedIn requests, from every thread together
_li_lock = threading.Lock()
_li_last = [0.0]


class Throttled(BoardError):
    """LinkedIn said "too many requests". Nothing more is asked of it until the next check."""


# Once LinkedIn throttles, every other thread would still make its own call, sleep 15 s and be
# refused again. Until this time (time.monotonic) every call fails at once instead. Half an hour
# covers the rest of a check and a page left open in the app.
THROTTLE_PAUSE = 1800
_throttled_until = 0.0


def _linkedin(url: str) -> str:
    """One LinkedIn guest page, spaced from the last one. A 429 waits once and tries again, and
    a second one raises Throttled rather than pressing on. A timeout or a 5xx is tried once more
    too: a read timeout cut several real searches short."""
    global _throttled_until
    for attempt in range(2):
        if time.monotonic() < _throttled_until:
            raise Throttled("LinkedIn asked for a pause (too many requests); trying again next check")
        with _li_lock:
            wait = _li_last[0] + LINKEDIN_GAP - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            _li_last[0] = time.monotonic()
        req = urllib.request.Request(url, headers={"User-Agent": BROWSER, "Accept-Language": "en-US,en"})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt == 0:
                time.sleep(15)
                continue
            if e.code in (429, 999):
                _throttled_until = time.monotonic() + THROTTLE_PAUSE
                raise Throttled("LinkedIn asked for a pause (too many requests); trying again next check") from e
            if e.code >= 500 and attempt == 0:
                time.sleep(3)
                continue
            raise BoardError(f"LinkedIn answered {e.code}") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            if attempt == 0:
                time.sleep(3)
                continue
            raise BoardError(f"could not reach LinkedIn ({getattr(e, 'reason', e)})") from e
    raise Throttled("LinkedIn asked for a pause")


def _grab(pattern: str, text: str) -> str:
    m = re.search(pattern, text, re.S)
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", m.group(1)))).strip() if m else ""


def linkedin_cards(page: str) -> list[dict]:
    """The job cards on one page of LinkedIn's guest search."""
    out = []
    for card in page.split("<li>")[1:]:
        jid = _grab(r'urn:li:jobPosting:(\d+)', card)
        title = _grab(r'base-search-card__title">(.*?)</h3>', card)
        if not jid or not title:
            continue
        loc = _grab(r'job-search-card__location">(.*?)</span>', card)
        out.append({"id": jid, "title": title, "location": loc,
                    "remote": "remote" in fold(loc) or "uzaktan" in fold(loc),
                    "url": f"https://www.linkedin.com/jobs/view/{jid}/",
                    "posted": _grab(r'datetime="(\d{4}-\d{2}-\d{2})"', card), "text": "",
                    "employer": _grab(r'base-search-card__subtitle">(.*?)</h4>', card)})
    return out


def linkedin_search(keywords: list[str], location: str, days: int = 1, pages: int = 10) -> tuple[list[dict], str]:
    """Postings from the last `days` days that LinkedIn finds for any of `keywords` in `location`,
    and "" or why the search stopped early. The text is left out: details() fetches it, only for
    what gets read. What was found before a throttle is still returned."""
    seen: dict[str, dict] = {}
    for kw in keywords:
        for n in range(pages):
            q = urllib.parse.urlencode({"keywords": kw, "location": location,
                                        "f_TPR": f"r{max(1, days) * 86400}", "start": n * 10})
            try:
                cards = linkedin_cards(_linkedin(
                    f"https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?{q}"))
            except BoardError as e:
                if not seen:
                    raise
                return list(seen.values()), str(e)
            fresh = [c for c in cards if c["id"] not in seen]
            seen.update((c["id"], c) for c in fresh)
            if len(cards) < 10 or not fresh:
                break
    return list(seen.values()), ""


def linkedin_details(jid: str) -> dict:
    """One LinkedIn posting's text, plus what its page says about seniority and applicants."""
    if not re.fullmatch(r"\d{1,20}", jid or ""):
        raise BoardError(f"{jid!r} is not a LinkedIn job id")
    page = _linkedin(f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{jid}")
    m = re.search(r'show-more-less-html__markup[^>]*>(.*?)</div>', page, re.S)
    criteria = dict(zip(
        [re.sub(r"\s+", " ", x).strip() for x in re.findall(r'job-criteria-subheader">(.*?)</h3>', page, re.S)],
        [re.sub(r"\s+", " ", unescape(x)).strip() for x in re.findall(r'job-criteria-text[^>]*>(.*?)</span>', page, re.S)]))
    closed = bool(re.search(r"No longer accepting applications", page))
    return {"text": html_to_text(m.group(1)) if m else "",
            "seniority": criteria.get("Seniority level", ""),
            "applicants": _grab(r'num-applicants__caption[^>]*>(.*?)<', page), "closed": closed}


def workable_search(location: str, pages: int = 20) -> list[dict]:
    """Every job Workable lists in `location`, at any company on Workable, with its full text."""
    out, token = [], ""
    for _ in range(pages):
        q = {"location": location} | ({"pageToken": token} if token else {})
        data = get_json("https://jobs.workable.com/api/v1/jobs?" + urllib.parse.urlencode(q))
        for j in data.get("jobs") or []:
            loc = j.get("location") or {}
            # The city is often a district ("Maslak"), so the province goes in too.
            parts = [loc.get("city"), loc.get("subregion"), loc.get("countryName")]
            place = ", ".join(dict.fromkeys(x for x in parts if x))
            out.append({"id": j["id"], "title": (j.get("title") or "").strip(),
                        "location": place or "; ".join(j.get("locations") or []),
                        "remote": j.get("workplace") == "remote", "url": j.get("url") or "",
                        "posted": _day(j.get("created")),
                        "text": _join(html_to_text(j.get("description") or ""),
                                      html_to_text(j.get("requirementsSection") or ""),
                                      html_to_text(j.get("benefitsSection") or "")),
                        "employer": (j.get("company") or {}).get("title") or ""})
        token = data.get("nextPageToken") or ""
        if not token:
            break
    return out


# ---------- finding a company's board ----------

_URLS = [
    (re.compile(r"^(?:job-)?boards(?:-api)?\.greenhouse\.io$"), "greenhouse", "path"),
    (re.compile(r"^jobs\.lever\.co$"), "lever", "path"),
    (re.compile(r"^jobs\.ashbyhq\.com$"), "ashby", "path"),
    (re.compile(r"^apply\.workable\.com$"), "workable", "path"),
    (re.compile(r"^(?:jobs|careers)\.smartrecruiters\.com$"), "smartrecruiters", "path"),
    (re.compile(r"^([a-z0-9-]+)\.recruitee\.com$"), "recruitee", "host"),
]


def from_url(text: str) -> tuple[str, str] | None:
    """(ats, board) from a link to a board or to one posting on it, else None."""
    t = text.strip()
    if not re.match(r"^https?://", t):
        if not re.match(r"^[\w.-]+\.[a-z]{2,}/", t):
            return None
        t = "https://" + t
    u = urllib.parse.urlparse(t)
    host = (u.hostname or "").lower()
    segs = [s for s in u.path.split("/") if s]
    for pattern, ats, where in _URLS:
        m = pattern.match(host)
        if not m:
            continue
        if where == "host":
            return ats, m.group(1)
        embedded = urllib.parse.parse_qs(u.query).get("for")      # greenhouse.io/embed/job_board?for=x
        if embedded and BOARD.match(embedded[0]):
            return ats, embedded[0]
        # boards-api.greenhouse.io/v1/boards/<board>/... and apply.workable.com/j/<code> are not
        # a board name in the first segment.
        if segs[:2] == ["v1", "boards"] and len(segs) > 2:
            return ats, segs[2]
        if segs and segs[0] not in ("j", "embed", "v1") and BOARD.match(segs[0]):
            return ats, segs[0]
    return None


def slugs(name: str) -> list[str]:
    """The board names a company called `name` most plausibly uses, best guess first."""
    f = fold(name)
    f = re.sub(r"\b(inc|ltd|llc|gmbh|a\.?s\.?|corp|co)\b\.?", " ", f)
    joined = re.sub(r"[^a-z0-9]+", "", f)
    dashed = re.sub(r"[^a-z0-9]+", "-", f).strip("-")
    return [s for s in dict.fromkeys([joined, dashed]) if s]


def detect(query: str) -> list[dict]:
    """Boards that might be this company's, with enough to tell whether they are.

    A guess from a name is only a guess: a board answers to its name whoever owns it, so each
    candidate carries the employer the board states and a few of its titles and places, and a
    person decides. A board with nothing open is left out, because Workable and SmartRecruiters
    answer for names nobody has registered with an empty list rather than an error.
    """
    pairs = [from_url(query)] if from_url(query) else [(a, s) for s in slugs(query) for a in ATS]

    def probe(pair):
        ats, board = pair
        try:
            found = fetch(ats, board)
        except BoardError:
            return None
        if not found:
            return None
        return {"ats": ats, "board": board, "label": LABEL[ats], "jobs": len(found),
                "employer": next((p["employer"] for p in found if p["employer"]), ""),
                "sample": [{"title": p["title"], "location": p["location"]} for p in found[:5]]}

    with ThreadPoolExecutor(max_workers=12) as ex:
        hits = [h for h in ex.map(probe, pairs) if h]
    return sorted(hits, key=lambda h: -h["jobs"])


# ---------- filters ----------

# Remote postings that name one of these are open to more than the countries they list.
REGIONS = ("worldwide", "anywhere", "global", "international", "emea", "europe")


def _has(text: str, term: str) -> bool:
    t = fold(term).strip()
    return bool(t) and re.search(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", text) is not None


def set_aside(posting: dict, filters: dict) -> str:
    """Why a posting is not worth a model's time, in words, or "" when it is.

    Free, so it runs on everything; reading a posting against the bank costs money, so it runs
    only on what gets through here. A posting with no location at all is never set aside for
    its location: a board that leaves the field blank (or, as one does, puts "Full-time" in it)
    says nothing about where the job is.
    """
    title = fold(posting.get("title", ""))
    wanted = [t for t in filters.get("titles") or [] if t.strip()]
    if wanted and not any(_has(title, t) for t in wanted):
        return "not one of your roles"
    unwanted = next((t for t in filters.get("exclude") or [] if _has(title, t)), None)
    if unwanted:
        return f"“{unwanted.strip()}” in the title"
    places = [p for p in filters.get("locations") or [] if p.strip() and fold(p) != "remote"]
    wants_remote = any(fold(p).strip() == "remote" for p in filters.get("locations") or [])
    loc = posting.get("location") or ""
    if not (places or wants_remote) or not loc.strip():
        return ""
    where = fold(loc)
    if any(_has(where, p) for p in places):
        return ""
    remote = posting.get("remote") or _has(where, "remote")
    if wants_remote and remote:
        # "Remote" next to named countries means remote from those countries, and a remote job
        # in the UK cannot be done from Istanbul. Remote naming nowhere, or naming a region wide
        # enough to plausibly include you, goes through, and the read checks the fine print.
        named = re.sub(r"\b(remote|hybrid|on-?site|office)\b", " ", where)
        if not re.search(r"[a-z]", named) or any(_has(where, r) for r in REGIONS):
            return ""
        elsewhere = re.sub(r"(?i)\bremote\b", "", loc).strip(" -,;/()")
        return f"remote, but only in {re.sub(r'\s*([,;])\s*[,;\s]*', r'\1 ', elsewhere)}"
    return f"in {loc}"
