"""FastAPI app + the on-disk store. Applications are folders; there is no database."""
from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import shutil
import tempfile
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from html import escape
from pathlib import Path

from fastapi import Body, FastAPI, Form, HTTPException, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse

from aligncv import boards as B
from aligncv import pack
from aligncv import radar as R
from aligncv import tailor as T
import yaml

from aligncv.render import (BANK_PATH, ROOT, bottom_gap_fraction, bullet_index, compile_pdf,
                            full_selection, load_bank, new_bullet_id, normalise_bullets,
                            render_tex, validate_sources)

APPS = ROOT / "applications"
STATUSES = ["draft", "applied", "interviewing", "offer", "rejected"]
SETTINGS = ROOT / "settings.json"
PROVIDERS = ["anthropic", "openai", "openrouter"]

app = FastAPI(title="AlignCV")
# /api/radar alone is about 3 MB of JSON, and it is re-fetched after every draft. Starlette leaves
# text/event-stream out of compression, which the progress feed needs: gzip would hold its ticks
# back until a buffer filled (tests/test_app.py checks that stays true).
app.add_middleware(GZipMiddleware, minimum_size=1000)


def model_error(e: Exception) -> str:
    """Turn a provider exception into something a person can act on."""
    text = str(e)
    name = type(e).__name__
    if "api_key" in text.lower() or name == "AuthenticationError":
        # Names the key of whichever provider is selected: telling an OpenAI user to fix
        # ANTHROPIC_API_KEY sent them to the wrong line of .env. Covers both a missing key
        # and one the provider rejected (expired, revoked, wrong project).
        return (f"No working API key. Put a valid {provider().upper()}_API_KEY in the .env "
                "file next to content.yaml, then restart the app.")
    # Before the 429 check: OpenAI answers an empty balance with a 429 too (insufficient_quota),
    # and calling that "rate limiting" had people waiting for something that never clears.
    if any(w in text.lower() for w in ("credit", "billing", "insufficient_quota")):
        return ("The provider rejected the request for billing reasons: the account is out of "
                "credits or quota. Add credits, or switch provider in Settings.")
    if name in ("RateLimitError", "APIStatusError") and "429" in text:
        return "The provider is rate limiting. Wait a moment and try again."
    if name in ("APIConnectionError", "APITimeoutError"):
        return "Could not reach the model. Check your connection and try again."
    return f"The model call failed: {text[:300]}"


# ---------- store ----------

def pretty_company(s: str) -> str:
    return s.replace("-", " ").title()


def listwords(items: list[str]) -> str:
    if len(items) < 2:
        return items[0] if items else ""
    return ", ".join(items[:-1]) + " and " + items[-1]


def slug(s: str) -> str:
    # Letters folded first: "Yazılım Mühendisi" was "yaz-l-m-m-hendisi" when anything outside
    # a-z became a dash. Plain ASCII names come out exactly as before, so no folder moves.
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", B.fold(s))).strip("-") or "untitled"


def app_dir(company: str, name: str) -> Path:
    # `name` reaches this straight from the URL, and one caller hands the result to rmtree,
    # so confirm the path really lands inside APPS before anything touches it.
    d = (APPS / slug(company) / name).resolve()
    if not d.is_relative_to(APPS.resolve()) or len(d.relative_to(APPS.resolve()).parts) != 2:
        raise HTTPException(404, f"no application {company}/{name}")
    if not (d / "state.json").exists():
        raise HTTPException(404, f"no application {company}/{name}")
    return d


def read_state(d: Path) -> dict:
    return json.loads((d / "state.json").read_text(encoding="utf-8"))


def write_atomic(path: Path, text: str) -> None:
    """Write via a temp file and rename: a crash mid-write must not truncate the original.

    The temp name is unique per call: a fixed `.tmp` let two writers (a chat turn and a
    status click, or two Radar drafts) overwrite each other's half-written file.
    """
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, 0o644)                  # mkstemp makes it 0600; the original was not
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def write_state(d: Path, state: dict) -> dict:
    write_atomic(d / "state.json", json.dumps(state, indent=2, ensure_ascii=False))
    return state


def provider() -> str:
    """Which provider everything runs on. Global on purpose: one switch moves the whole app,
    so a draft is never quietly tied to whatever was selected the day it was made.

    The .env value is the default; the file only exists once it has been switched in the UI.
    """
    if SETTINGS.exists():
        chosen = json.loads(SETTINGS.read_text(encoding="utf-8")).get("provider")
        if chosen in PROVIDERS:
            return chosen
    return T.PROVIDER


def notes_path(company: str) -> Path:
    return APPS / slug(company) / "company.md"


def read_notes(company: str) -> str:
    p = notes_path(company)
    return p.read_text(encoding="utf-8") if p.exists() else ""


# ---------- progress ----------

# job id -> queue of lines. Single user on localhost, so a dict is the whole mechanism.
# The work stays on its own plain POST; this is a side channel the page listens to, which
# keeps every existing response shape intact.
PROGRESS: dict[str, queue.Queue] = {}


def open_progress(job: str) -> None:
    """Start buffering before the work does. The page subscribes around the same moment it
    posts, and without this the first stages race the subscriber and are simply lost."""
    if job:
        PROGRESS.setdefault(job, queue.Queue())


def emit(job: str | None, text: str | None) -> None:
    q = PROGRESS.get(job or "")
    if q:
        q.put(text)


@app.get("/api/progress/{job}")
def api_progress(job: str) -> StreamingResponse:
    """Server-sent events for one build. Ends when the worker posts a sentinel or nobody comes."""
    q: queue.Queue = PROGRESS.setdefault(job, queue.Queue())

    def events():
        # A reasoning model writes nothing for most of the wait: the first live run spent 75 of
        # 93 seconds emitting no text at all. So the clock ticks on its own, and silence still
        # looks like progress rather than a hang.
        t0 = time.perf_counter()
        last = "Working"
        try:
            while True:
                try:
                    line = q.get(timeout=3)
                except queue.Empty:
                    if time.perf_counter() - t0 > 420:
                        break                     # a stalled build must not hold a thread forever
                    yield f"data: {json.dumps({'text': last, 'secs': int(time.perf_counter() - t0)})}\n\n"
                    continue
                if line is None:
                    break
                last = line
                yield f"data: {json.dumps({'text': line, 'secs': int(time.perf_counter() - t0)})}\n\n"
        finally:
            PROGRESS.pop(job, None)

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---------- render, with the one-page guards ----------

# A one-page selection can still be too thin: one matching job and one matching project
# leaves a band of white space that reads as unfinished. Measured on real selections: a
# healthy, multi-entry page leaves 0.06-0.13 of its height empty below the last line; a
# page built from a single experience entry and a single project leaves 0.23-0.49. 0.2
# sat between those two, but a third group turned up: on 11 Oct, 25 saved resumes measured
# 0.05-0.144 or 0.184-0.199, and a page at 0.199 (Halcyon, a fifth of the page white, the
# Microsoft internship left out) passed as full. 0.16 splits the 25.
MIN_BOTTOM_GAP = 0.16
# Once a page is short enough to fill, the reserve fills it to where full pages sit (0.05-0.144,
# median about 0.1) rather than stopping just under the trigger: stopping at the first item past
# 0.16 left Comet Games at 0.154 with reserve items unused that still fit.
FULL_GAP = 0.10


def timed_compile(tex: str, d: Path) -> tuple:
    """compile_pdf, logged beside the model calls. The wait for a draft is model plus
    tectonic, and a number for only half of it would point at the wrong half."""
    t0 = time.perf_counter()
    out = compile_pdf(tex, d)
    T.log_usage("tectonic", "render", 0, 0, secs=time.perf_counter() - t0)
    return out


def writing_progress(job: str | None):
    """Report the draft as it is actually written.

    A word count is a loading bar with extra steps. The response streams as JSON, so each
    point can be shown the moment its closing quote arrives, and the wait becomes the draft
    appearing rather than a number going up.
    """
    if not job:
        return None
    state = {"sent": 0, "phase": ""}
    done = re.compile(r'"text"\s*:\s*"((?:[^"\\]|\\.)*)"')

    def on_delta(snapshot: str) -> None:
        # The schema emits the selection first and the requirement analysis last, so the same
        # field name means a resume point early on and a requirement later.
        phase = "gaps" if '"gaps"' in snapshot else "draft"
        if phase != state["phase"]:
            state["phase"] = phase
            if phase == "gaps":
                emit(job, "Checking the posting against your content")
        if phase != "draft":
            return
        found = done.findall(snapshot)
        # A rejected draft is retried, and the second stream starts from nothing. Without
        # this the counter is still at the first attempt's total and the retry looks like a
        # minute of dead screen.
        if len(found) < state["sent"]:
            state["sent"] = 0
        for line in found[state["sent"]:]:
            clean = line.replace("\\n", " ").replace('\\"', '"').strip()
            if clean:
                emit(job, clean if len(clean) <= 96 else clean[:95] + "\u2026")
        state["sent"] = len(found)

    return on_delta


def fill_from_reserve(d: Path, state: dict, bank: dict, job: str | None,
                      known: tuple[int, float] | None = None) -> bool:
    """Fill a short page from the reserve the model already wrote; True if that closed the gap.

    A second model call guessing at a length it cannot see cost 40-80s on most drafts and still
    left some short. A render is a second, so this measures instead. Whatever it adds gets its own
    reason card and chat line, because the model's own cards were written before it happened.
    Leaves resume.pdf rendered from state["selection"] either way. `known` is the (pages, gap)
    of the selection as it is on disk now.
    """
    reserve = state.get("reserve") or []
    if not reserve:
        return False
    emit(job, "There's blank space left. Trying what the draft held in reserve")

    # What resume.pdf was last compiled from. Each compile is about a second, so the page is not
    # rebuilt from a selection it already shows.
    on_disk = state["selection"] if known else None

    def measure(sel: dict) -> tuple[int, float]:
        nonlocal on_disk
        pdf, pages = timed_compile(render_tex(sel, bank), d)
        on_disk = sel
        return pages, bottom_gap_fraction(pdf)

    sel, taken, gap = pack.fill(state["selection"], reserve, measure, FULL_GAP, known)
    if sel != on_disk:
        timed_compile(render_tex(sel, bank), d)   # the last try was a rejected spill
    if taken:
        state["selection"] = sel
        state["reserve"] = [r for r in reserve if r not in taken]
        whys = [r["why"] for r in taken]
        state["reasons"] = [*(state.get("reasons") or []),
                            {"title": "Filled the page from the reserve",
                             "detail": "Added after measuring the page: " + "; ".join(whys) + "."}]
        state["messages"].append(
            {"role": "assistant", "content": "_(filled the page from the reserve: "
             + "; ".join(whys) + ")_"})
    return gap <= MIN_BOTTOM_GAP


def fit_failed(state: dict, standing: str, why: str) -> None:
    """Say in the chat that the trim or fill step failed. The draft is already usable as it is,
    and a 429 in a one-page nicety must not take down the paid-for draft behind it."""
    state["messages"].append(
        {"role": "assistant", "content": f"_(the auto-fit step failed, {standing}: {why[:200]})_"})


def render_state(d: Path, state: dict, bank: dict, *, allow_retry: bool = True,
                 job: str | None = None) -> dict:
    """Render to PDF, then fix the page length: a draft that spills past one page gets cut,
    one that lands short with a wide blank band gets filled.

    Two passes, not one. These used to be exclusive branches off a single render, so a trim
    that overshot — and they do overshoot, a two-page draft came back as a page and a half of
    white — left a gap nothing ever looked at. Capped at two: trim and fill pull against each
    other, and a third call only pays to watch them oscillate."""
    pdf, pages = timed_compile(render_tex(state["selection"], bank), d)
    for _ in range(2 if allow_retry else 0):
        if pages > 1:
            emit(job, f"It came to {pages} pages. Cutting it back to one")
            try:
                out = T.tailor(
                    (d / "job.md").read_text(encoding="utf-8"),
                    bank=bank,
                    company_notes=read_notes(state["company"]),
                    selection=state["selection"],
                    provider=provider(),
                    note=(f"The previous selection rendered {pages} pages. It must be exactly one. "
                          f"Cut roughly {6 * (pages - 1)} lines — drop the least relevant project or "
                          "bullets, or merge bullets. Do not shrink Education. Cut the least that "
                          "lands it on one page: a half-empty page reads worse than a full one."),
                )
            except Exception as e:
                fit_failed(state, f"it is still {pages} pages", model_error(e))
                break
            state["selection"] = T.to_selection_dict(out.selection)
            state["reserve"] = [r.model_dump() for r in out.reserve]
            state["messages"].append(
                {"role": "assistant", "content": f"_(auto-trimmed: it rendered {pages} pages)_\n\n{out.reply}"}
            )
            pdf, pages = timed_compile(render_tex(state["selection"], bank), d)
        elif bottom_gap_fraction(pdf) > MIN_BOTTOM_GAP:
            try:
                closed = fill_from_reserve(d, state, bank, job,
                                           (pages, bottom_gap_fraction(pdf)))
            except Exception as e:
                # The measuring may have left a rejected try as the last thing compiled, so put
                # the kept selection back on disk. If that fails too the page itself is broken
                # and that error is the one to show.
                fit_failed(state, "the page is left as it was", str(e))
                pdf, pages = timed_compile(render_tex(state["selection"], bank), d)
                break
            if closed:
                pdf, pages = d / "resume.pdf", 1
                break
            emit(job, "There's a lot of blank space left. Filling out the page")
            thin = state["selection"]
            try:
                out = T.tailor(
                    (d / "job.md").read_text(encoding="utf-8"),
                    bank=bank,
                    company_notes=read_notes(state["company"]),
                    selection=thin,
                    provider=provider(),
                    note=("The previous selection left a large blank band at the bottom of the page. "
                          "Add the next most relevant project or experience entry, or a bullet to an "
                          "existing one, to fill the page. It must still be exactly one page."),
                )
            except Exception as e:
                fit_failed(state, "the page is left as it was", model_error(e))
                break
            state["selection"] = T.to_selection_dict(out.selection)
            state["reserve"] = [r.model_dump() for r in out.reserve]
            pdf, pages = timed_compile(render_tex(state["selection"], bank), d)
            if pages > 1:
                # A short page is a blemish; a two-page resume is a broken one. This branch is the
                # only place that can take a valid draft and make it invalid, so it hands back what
                # it was given rather than spending another call trying to land it.
                state["selection"] = thin
                pdf, pages = timed_compile(render_tex(thin, bank), d)
                state["messages"].append(
                    {"role": "assistant", "content": "_(the page had room left, but filling it ran to "
                     "two pages, so the shorter draft stands)_"}
                )
                break
            state["messages"].append(
                {"role": "assistant", "content": f"_(auto-filled: the page had room left)_\n\n{out.reply}"}
            )
        else:
            break
    state["pages"] = pages
    return state


_STOP = set("a an the and or of to for in on with into at by from as is are be that this their they "
            "them it its we our you your who".split())


def note_words(text: str, company: str) -> set[str]:
    """A note's content words, crudely stemmed, without its date or the company's own name."""
    text = re.sub(r"^-?\s*\d{4}-\d{2}-\d{2}:\s*", "", text.strip()).lower()
    for w in company.lower().replace("-", " ").split():
        text = text.replace(w, " ")
    return {re.sub(r"(ing|ed|es|s)$", "", w) if len(w) > 4 else w
            for w in re.findall(r"[a-z0-9]+", text) if w not in _STOP}


def restates(note: str, notes: str, company: str) -> bool:
    """Whether a note mostly repeats one already written.

    The model is shown the notes and is told to return "" when it has nothing new, and on most
    turns it restates one anyway: Comet Games collected eleven rewordings of "quick prototypes
    into production" across two applications, and all eleven went into every request. Rewordings
    measured on the real notes share 55-100% of their words; different facts about the same
    company (Kestrel's quant desk and its iOS team) share none.
    """
    new = note_words(note, company)
    for line in notes.splitlines():
        old = note_words(line, company)
        if new and old and len(new & old) / min(len(new), len(old)) >= 0.5:
            return True
    return False


def apply_note(company: str, note: str) -> None:
    if not note.strip() or restates(note, read_notes(company), company):
        return
    p = notes_path(company)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(f"\n- {date.today().isoformat()}: {note.strip()}\n")


# ---------- routes ----------

@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return (Path(__file__).parent / "templates" / "index.html").read_text(encoding="utf-8")


# Whole-page innerText is mostly chrome: nav, cookie banner, "People also viewed", footer.
# On a job board that means other companies and other job titles land in the prompt. So: use
# whatever the user selected if they selected anything, else the main content region, else body.
BOOKMARKLET = (
    "javascript:(function(){"
    "var s=((window.getSelection&&String(window.getSelection()))||'').trim();"
    "var e=document.querySelector('main,article,[role=main]')||document.body;"
    "var t=(s.length>200?s:e.innerText).slice(0,20000);"
    "var f=document.createElement('form');f.method='POST';"
    "f.action='%(base)s/capture';f.target='_blank';"
    "var a=function(n,v){var i=document.createElement('input');i.type='hidden';i.name=n;"
    "i.value=v;f.appendChild(i)};"
    "a('text',t);a('url',location.href);"
    "document.body.appendChild(f);f.submit();f.remove();})()"
)


@app.post("/capture", response_class=HTMLResponse)
def capture(text: str = Form(""), url: str = Form("")) -> str:
    """Receive a job page captured from the browser and open the intake form with it."""
    page = (Path(__file__).parent / "templates" / "index.html").read_text(encoding="utf-8")
    # json.dumps does not escape "<", so a hostile posting containing </script> executed
    # script in this app's origin — with read/write access to the whole bank.
    payload = json.dumps({"text": text, "url": url}).replace("<", "\\u003c")
    return page.replace("<title>AlignCV</title>",
                        f"<title>AlignCV</title>\n<script>window.__capture={payload}</script>", 1)


@app.get("/bookmarklet", response_class=HTMLResponse)
def bookmarklet_page(request: Request) -> str:
    href = BOOKMARKLET % {"base": str(request.base_url).rstrip("/")}
    base = str(request.base_url).rstrip("/")
    ext = ROOT / "extension"
    return f"""<!doctype html><meta charset=utf-8><title>AlignCV — Capture a job</title>
<style>
 body{{font:15px/1.6 ui-sans-serif,system-ui,sans-serif;background:#F4F1EA;color:#1C1C18;
      margin:0;padding:64px 24px;display:flex;justify-content:center}}
 main{{max-width:640px;background:#FCFBF9;border:1px solid #D5CEBE;border-radius:10px;padding:36px}}
 h1{{font-size:26px;letter-spacing:-.02em;margin:0 0 8px}} h2{{font-size:18px;margin:32px 0 4px}}
 p{{color:#55534C}} code{{background:#F4F1EA;border:1px solid #D5CEBE;padding:2px 5px;border-radius:4px;font-size:13px;word-break:break-all}}
 .grab{{display:inline-block;margin:14px 0;padding:12px 20px;background:#1E293B;color:#fff;
        border-radius:6px;text-decoration:none;font-weight:600;cursor:grab}}
 .grab:hover{{background:#0F172A}}
 ol{{padding-left:20px}} li{{margin-bottom:8px}}
 .note{{margin-top:30px;padding:14px 16px;background:#FBF3E3;border-left:3px solid #B45309;border-radius:6px;font-size:14px}}
</style>
<main>
<h1>Capture a job</h1>
<p>Open a posting in AlignCV with the description and the link already filled in, without
copy-paste.</p>

<h2>Brave or Chrome: the extension</h2>
<p>Adds an <strong>Open in AlignCV</strong> button to LinkedIn job pages, and a toolbar button for
any other site. On LinkedIn it reads the job panel only, not the list or the sidebar.</p>
<ol>
  <li>Open <code>brave://extensions</code> (or <code>chrome://extensions</code>) and turn on
      <strong>Developer mode</strong>.</li>
  <li>Click <strong>Load unpacked</strong> and choose <code>{escape(str(ext))}</code>.</li>
  <li>Pin it from the puzzle-piece menu if you want the toolbar button in view.</li>
</ol>

<h2>Any other browser: the bookmarklet</h2>
<p>Drag this to your bookmarks bar (<code>Ctrl+Shift+B</code> shows it), then click it on a posting.
Select the description first if you can; otherwise it takes the page's main content.</p>
<a class="grab" href="{href}">Capture this job</a>
<p>Some browsers, Brave among them, can stop a public site from posting to this machine. If the new
tab stays white, use the extension.</p>

<p class="note">Both read the page you are already looking at. Neither makes a request to the job
site, so there is nothing to block and no account to risk.<br><br>
The bookmarklet points at <code>{base}</code>, the extension at <code>http://127.0.0.1:8000</code>.
Start the app there, or drag a fresh bookmarklet.</p>
</main>"""


@app.get("/api/settings")
def api_settings() -> dict:
    return {"provider": provider(), "providers": PROVIDERS}


@app.put("/api/settings")
def api_save_settings(provider_: str = Body(..., embed=True, alias="provider")) -> dict:
    if provider_ not in PROVIDERS:
        raise HTTPException(400, f"Unknown provider. Pick one of: {', '.join(PROVIDERS)}.")
    # Kept, not replaced: settings.json also holds the Radar's phone alert topic.
    kept = json.loads(SETTINGS.read_text(encoding="utf-8")) if SETTINGS.exists() else {}
    write_atomic(SETTINGS, json.dumps({**kept, "provider": provider_}, indent=2))
    return {"provider": provider_, "providers": PROVIDERS}


@app.get("/api/bank")
def api_bank() -> dict:
    return load_bank()


BANK_HEADER = """\
# AlignCV content bank — the single source of truth.
# Bullet identity is "<item id>.<index>", cited by every bullet on every resume.
# Edited through the app's "Your content" view, or by hand.
"""


def load_states() -> list[tuple[Path, dict]]:
    """Every readable application. An unreadable one is skipped, not fatal to the rest."""
    out = []
    for f in sorted(APPS.glob("*/*/state.json")):
        try:
            out.append((f, json.loads(f.read_text(encoding="utf-8"))))
        except (OSError, ValueError):
            continue
    return out


def cited_everywhere() -> dict[str, list[str]]:
    """Which bank bullet ids, skills and technologies each stored application depends on."""
    out: dict[str, list[str]] = {}
    for f, s in load_states():
        sel = s.get("selection") or {}
        used = {src for sec in ("experience", "projects")
                for item in sel.get(sec) or []
                for b in item.get("bullets") or []
                for src in b.get("sources") or []}
        used |= {f"skill:{x}" for group in (sel.get("skills") or {}).values() for x in group}
        used |= {f"tech:{i['id']}:{x}" for i in sel.get("projects") or [] for x in i.get("tech") or []}
        if used:
            out[f"{f.parent.parent.name}/{f.parent.name}"] = sorted(used)
    return out


@app.put("/api/bank")
def api_save_bank(bank: dict = Body(...)) -> dict:
    for section in ("experience", "projects"):
        ids = [i.get("id") for i in bank.get(section) or []]
        if not all(ids):
            raise HTTPException(400, f"every {section} entry needs an id")
        if len(ids) != len(set(ids)):
            raise HTTPException(400, f"duplicate {section} ids: {ids}")
        for item in bank[section]:
            if not (item.get("bullets") or []):
                raise HTTPException(400, f"{item['id']!r} has no points")
    normalise_bullets(bank)
    taken = {b["id"] for section in ("experience", "projects")
             for item in bank[section] for b in item["bullets"] if b.get("id")}
    for section in ("experience", "projects"):
        for item in bank[section]:
            for b in item["bullets"]:
                if not b.get("id") or not str(b["id"]).startswith(f"{item['id']}."):
                    b["id"] = new_bullet_id(item["id"], taken)   # new, or moved between entries
                    taken.add(b["id"])

    # A citation is a position, so REORDERING a point keeps every id and silently re-points
    # saved resumes at different text. Comparing the set of ids cannot see that; compare what
    # each cited id now MEANS. Skills and project tech are validated at render time too, so
    # removing one in use breaks the application just as badly.
    # Points carry stable ids, so reordering and editing can no longer re-point a citation.
    # Deleting one still orphans it, and skills and project tech are validated at render time.
    now = bullet_index(bank)
    bank_skills = {s for g in (bank.get("skills") or {}).values() for s in g}
    bank_tech = {p["id"]: set(p.get("tech") or []) for p in bank.get("projects") or []}

    broken: dict[str, list[str]] = {}
    for app_, used in cited_everywhere().items():
        lost = []
        for ref in used:
            if ref.startswith("skill:"):
                if ref[6:] not in bank_skills:
                    lost.append(f"the skill {ref[6:]!r}")
            elif ref.startswith("tech:"):
                _, pid, name = ref.split(":", 2)
                if name not in bank_tech.get(pid, set()):
                    lost.append(f"{name!r} on {pid}")
            elif ref not in now:
                lost.append("a point it quotes")
        if lost:
            broken[app_] = sorted(set(lost))
    if broken:
        named = []
        for app_, lost in broken.items():
            try:
                s = read_state(app_dir(*app_.split("/", 1)))
                where = f"{s['role']} at {pretty_company(s['company'])}"
            except Exception:
                where = app_
            named.append(f"{where} still needs {listwords(sorted(set(lost)))}")
        raise HTTPException(409, "; ".join(named) + ".")

    try:
        render_tex(full_selection(bank), bank)          # proves the shape still renders
    except Exception as e:
        raise HTTPException(400, f"the bank no longer renders: {e}")

    write_atomic(BANK_PATH, BANK_HEADER + yaml.safe_dump(bank, allow_unicode=True, sort_keys=False))
    return bank


@app.post("/api/posting/read")
def api_read_posting(text: str = Body(..., embed=True)) -> dict:
    """Pre-fill company and role from the pasted posting. Suggestion only — nothing is saved."""
    try:
        r = T.read_posting(text, provider=provider())
    except Exception as e:
        raise HTTPException(502, model_error(e))
    # `body` is a suggestion the user sees and can reject; job.md is whatever they submit.
    return {"company": r.company, "role": r.role, "body": r.body}


@app.post("/api/bank/draft")
def api_draft_entry(text: str = Body(..., embed=True)) -> dict:
    """Turn free text into a proposed bank entry. Proposes only — nothing is written."""
    try:
        d = T.draft_bank_entry(text, provider=provider())
    except Exception as e:
        raise HTTPException(502, model_error(e))
    common = {"id": d.id, "tech": d.tech, "bullets": d.bullets}
    item = ({"kind": "experience", "role": d.name, "org": d.org,
             "location": d.location, "dates": d.dates, **common}
            if d.kind == "experience" else
            {"kind": "project", "name": d.name, "subtitle": d.subtitle,
             "context": d.context, "link": d.link, **common})
    return {"item": item, "missing": d.missing}


@app.get("/api/tree")
def api_tree() -> list[dict]:
    # Read once and grouped: this used to re-read every state.json for each company.
    by_company: dict[Path, list[dict]] = {}
    for f, s in load_states():
        by_company.setdefault(f.parent.parent, []).append(
            {"slug": f.parent.name, "role": s.get("role", f.parent.name),
             "status": s.get("status", "draft"), "created": s.get("created", "")})
    tree = []
    for company in sorted(p for p in APPS.glob("*") if p.is_dir()):
        apps = by_company.get(company, [])
        tree.append({"company": company.name, "apps": sorted(apps, key=lambda a: a["created"], reverse=True)})
    return tree


@app.post("/api/apps")
def api_create(company: str = Body(...), role: str = Body(...),
               jd: str = Body(...), url: str = Body(""), job: str = Body(""),
               radar: str = Body("")) -> dict:
    return create_application(company, role, jd, url, job=job, radar=radar)


@app.post("/api/apps/general")
def api_create_general(aim: str = Body(""), notes: str = Body(""), job: str = Body("")) -> dict:
    """A resume for when someone asks for one and there is no posting to tailor it to."""
    return create_application("General", aim.strip() or "Resume", T.general_posting(aim, notes),
                              job=job, general=True)


def claim_folder(parent: Path, base: str) -> Path:
    """Make a new application folder nobody else holds, `base`, else `base-2`, `base-3`.

    state.json lands 25-200s after the folder is chosen, so checking for it said "free" to a
    second draft of the same role that started meanwhile (the Radar drafts two at once), and
    the two wrote into one folder. mkdir either makes the folder or fails, atomically.
    """
    parent.mkdir(parents=True, exist_ok=True)
    for n in range(1, 1000):
        d = parent / (base if n == 1 else f"{base}-{n}")
        try:
            d.mkdir()
            return d
        except FileExistsError:
            continue
    raise HTTPException(409, f"too many applications named {parent.name}/{base}")


def drop_folder(d: Path) -> None:
    """Remove a draft that never got saved, and its company folder when that leaves it empty."""
    shutil.rmtree(d, ignore_errors=True)
    try:
        d.parent.rmdir()                  # only succeeds when empty; a sibling draft keeps it
    except OSError:
        pass


def create_application(company: str, role: str, jd: str, url: str = "", *, job: str = "",
                       radar: str = "", live: bool = True, general: bool = False) -> dict:
    """Draft one application: tailor, typeset, save. `live` streams the draft as it is written
    and ends the progress feed when done; a batch passes False and reports per application."""
    bank = load_bank()
    d = claim_folder(APPS / slug(company), f"{date.today().isoformat()}-{slug(role)}")
    name = d.name
    (d / "job.md").write_text(jd, encoding="utf-8")

    try:
        open_progress(job)
        emit(job, "Reading your content" if general else "Reading your content and the posting")
        out = T.tailor(jd, bank=bank, company_notes=read_notes(company), provider=provider(),
                       on_delta=writing_progress(job) if live else None)
    except Exception as e:
        drop_folder(d)                                # no half-made applications, no empty company
        raise HTTPException(502, model_error(e))
    state = {
        "company": slug(company), "role": role, "url": url, "status": "draft",
        **({"general": True} if general else {}),
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "selection": T.to_selection_dict(out.selection),
        "reserve": [r.model_dump() for r in out.reserve],
        "reasons": [r.model_dump() for r in out.reasons], "gaps": out.gaps.model_dump(),
        "fit": T.fit_verdict(out.gaps.requirements, role), "gaps_bank": bank_fingerprint(bank),
        "messages": [{"role": "assistant", "content": out.reply}],
        "pages": 0,
    }
    apply_note(company, out.company_note)
    # Saved before typesetting: that step can still fail, and the draft cost 25-200s of model time.
    write_state(d, state)
    if radar:
        # The Radar shows this posting as tailored from now on, and links to the application.
        R.update(lambda s: s["postings"].get(radar, {}).update(app=f"{slug(company)}/{name}"))
    try:
        if live:
            emit(job, "Typesetting the PDF")
        state = render_state(d, state, bank, job=job if live else None)
    except Exception as e:
        raise HTTPException(500, f"The draft was saved, but the resume would not compile: {e}. "
                                 f"Open {pretty_company(slug(company))} / {role} in the sidebar and "
                                 "press Rebuild PDF.")
    if live:
        emit(job, None)
    write_state(d, state)
    return {"company": slug(company), "slug": name, "state": state}


@app.get("/api/apps/{company}/{name}")
def api_get(company: str, name: str) -> dict:
    d = app_dir(company, name)
    prep, state = d / "prep.json", read_state(d)
    return {"state": state, "jd": (d / "job.md").read_text(encoding="utf-8"),
            "company_notes": read_notes(company),
            "prep": json.loads(prep.read_text(encoding="utf-8")) if prep.exists() else None,
            # Reopening shows the saved letter, edits and all, instead of paying for a new one.
            "letter": read_letter(d, state, load_bank())}


@app.put("/api/apps/{company}/{name}")
def api_update(company: str, name: str, selection: dict | None = Body(None),
               status: str | None = Body(None)) -> dict:
    d = app_dir(company, name)
    state = read_state(d)
    if status is not None:
        if status not in STATUSES:
            raise HTTPException(400, f"status must be one of {STATUSES}")
        if status != state.get("status"):
            # When each step happened, so "applied 12 days ago" is a fact rather than a guess.
            state.setdefault("history", []).append(
                {"status": status, "at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
        state["status"] = status
    if selection is not None:
        bank = load_bank()
        try:
            validate_sources(selection, bank)
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            raise HTTPException(400, f"That selection is not usable: {e}")
        state["selection"] = selection
        # ponytail: a hand edit is the user's call — never auto-trim it out from under them.
        render_state(d, state, bank, allow_retry=False)
    return {"state": write_state(d, state)}


@app.delete("/api/apps/{company}/{name}")
def api_delete(company: str, name: str) -> dict:
    """Remove one application, and the company with it when it was the last one there.

    A company folder with no applications left would still be listed in the sidebar, and its
    company.md holds notes that only mean anything alongside an application. Both go, which
    is why the interface names the notes before asking.
    """
    d = app_dir(company, name)          # 404s unless it is a real application inside APPS
    shutil.rmtree(d)
    company_gone = not any(x.is_dir() for x in d.parent.iterdir())
    if company_gone:
        shutil.rmtree(d.parent)
    return {"company": slug(company), "slug": name, "company_removed": company_gone}


def bank_fingerprint(bank: dict) -> str:
    """What a draft's requirement verdicts were judged against.

    `met` means something in the bank backs the line, so with the same posting and the same bank
    the verdicts cannot legitimately change. Asking again anyway is what made them drift: a chat
    edit that only moved bullets around turned a Good fit (3 of 4) into A stretch (2 of 5), with
    one requirement rescored and another reclassified as checkable. never_claim is left out: it
    corrects wording, and a rule about where one bullet may appear is no reason to rescore."""
    judged = {k: v for k, v in bank.items() if k != "never_claim"}
    return hashlib.sha256(json.dumps(judged, sort_keys=True, ensure_ascii=False, default=str)
                          .encode()).hexdigest()[:16]


# Sent when the bank changed since the verdicts were made, so the model rescores against new
# evidence instead of re-reading the posting from scratch and splitting it into different lines.
REJUDGE_NOTE = """The content bank changed since these requirements were judged. Keep the same requirement lines,
in the same order, with the same `text`, `hard`, `checkable`, `eligibility` and `core`. Re-judge
only `met` and `evidence`, against the current bank:

{requirements}"""


@app.post("/api/apps/{company}/{name}/chat")
def api_chat(company: str, name: str, message: str = Body(..., embed=True)) -> dict:
    d = app_dir(company, name)
    state, bank = read_state(d), load_bank()
    # Without this the model cannot tell "shorter" from "shorter than the last attempt",
    # so asking twice was two independent guesses.
    history = [m for m in state["messages"] if m.get("role") in ("user", "assistant")][-8:]
    while history and history[0]["role"] != "user":
        history.pop(0)
    fingerprint = bank_fingerprint(bank)
    old_reqs = (state.get("gaps") or {}).get("requirements") or []
    # A draft from before fingerprints were kept is judged once more, then held steady.
    rejudge = state.get("gaps_bank") != fingerprint or not old_reqs
    note = (REJUDGE_NOTE.format(requirements=json.dumps(old_reqs, ensure_ascii=False, indent=1))
            if rejudge and old_reqs and state.get("gaps_bank") else None)
    try:
        out = T.tailor(
            (d / "job.md").read_text(encoding="utf-8"), bank=bank,
            company_notes=read_notes(company), selection=state["selection"], instruction=message,
            history=history, note=note, provider=provider(),
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, model_error(e))
    new_selection = T.to_selection_dict(out.selection)
    # An unchanged selection means nothing on the page moved: either a question ("should this
    # say X or Y") that RULES tells the model to answer without editing, or the new pushback
    # rule declining a clearly bad instruction and asking for confirmation instead. Both are
    # free rides: no re-render (the PDF on disk still matches), and no re-derived gaps/fit,
    # which the owner has already flagged as a source of verdict drift on content that never
    # changed.
    unchanged = new_selection == state["selection"]
    state["selection"] = new_selection
    state["reserve"] = [r.model_dump() for r in out.reserve]
    state["messages"] += [{"role": "user", "content": message},
                          {"role": "assistant", "content": out.reply}]
    apply_note(company, out.company_note)
    if rejudge:
        state["gaps"] = out.gaps.model_dump()
        state["fit"] = T.fit_verdict(out.gaps.requirements, state.get("role", ""))
        state["gaps_bank"] = fingerprint
    else:
        # What the page leaves out moves with the page, unlike what the bank can back.
        state.setdefault("gaps", {})["keywords_absent"] = out.gaps.keywords_absent
    if unchanged:
        return {"state": write_state(d, state)}
    state["reasons"] = [r.model_dump() for r in out.reasons]
    write_state(d, state)          # persist the paid-for turn before the render can fail
    return {"state": write_state(d, render_state(d, state, bank))}


@app.post("/api/apps/{company}/{name}/render")
def api_render(company: str, name: str) -> dict:
    d = app_dir(company, name)
    state = render_state(d, read_state(d), load_bank(), allow_retry=False)
    return {"pages": write_state(d, state)["pages"]}


def download_name(state: dict, bank: dict) -> str:
    """What the file is called in a recruiter's downloads folder.

    Their name first, because that is what a person sorts and searches by, then the role so
    two applications are told apart, then the company. Taken from the bank rather than
    hardcoded: this used to say deniz-ornek for whoever ran it.

    Folded to ASCII because the name is sent in a Content-Disposition header and travels
    through upload forms of unknown vintage; the PDF itself still spells it properly.
    """
    name = ((bank.get("profile") or {}).get("name") or "").strip()
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    # A general resume goes to whoever asked: "Deniz Ornek - AI Engineer.pdf", no "General".
    company = "" if state.get("general") else pretty_company(state.get("company") or "")
    parts = [ascii_name, (state.get("role") or "").strip(), company]
    stem = " - ".join(p for p in parts if p) or "resume"
    return re.sub(r'[\\/:*?"<>|]+', "", stem).strip() + ".pdf"


@app.get("/api/apps/{company}/{name}/pdf")
def api_pdf(company: str, name: str, download: bool = False) -> FileResponse:
    d = app_dir(company, name)
    pdf = d / "resume.pdf"
    if not pdf.exists():
        raise HTTPException(404, "not rendered yet")
    if not download:
        return FileResponse(pdf, media_type="application/pdf")
    s = read_state(d)
    return FileResponse(pdf, media_type="application/pdf",
                        filename=download_name(s, load_bank()))


def letter_check_args(d: Path, state: dict) -> dict:
    """What a letter is checked against besides the bank: the posting, its requirement list,
    and the names that are always fine to say, the company's own and the role."""
    reqs = (state.get("gaps") or {}).get("requirements") or []
    return {"posting": (d / "job.md").read_text(encoding="utf-8"),
            "watch": "\n".join(r.get("text", "") for r in reqs),
            "company": pretty_company(state.get("company") or ""), "role": state.get("role") or ""}


def read_letter(d: Path, state: dict, bank: dict) -> dict | None:
    """The saved letter and its flags, or None before one is written.

    Flags are worked out on every read rather than stored: the check is free and needs no
    model, so it always matches the letter as it now stands, hand edits included, and the
    bank as it now stands.
    """
    p = d / "cover-letter.md"
    if not p.exists():
        return None
    text = p.read_text(encoding="utf-8")
    made = datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")
    return {"text": text, "made": made,
            "flags": T.check_letter(text, bank, selection=state.get("selection"),
                                    **letter_check_args(d, state))}


@app.post("/api/apps/{company}/{name}/cover-letter")
def api_cover_letter(company: str, name: str, instruction: str = Body("", embed=True),
                     text: str = Body("", embed=True)) -> dict:
    """Write the letter, or with an instruction revise it.

    `text` is what the editor holds, unsaved edits included, so "shorter" shortens the letter
    on screen rather than the one last saved. Without it the saved letter is the one revised.
    """
    d = app_dir(company, name)
    state, bank = read_state(d), load_bank()
    saved = d / "cover-letter.md"
    current = text or (saved.read_text(encoding="utf-8") if saved.exists() else "")
    args = letter_check_args(d, state)
    try:
        letter, _ = T.cover_letter(args.pop("posting"), state["selection"], bank=bank,
                                   company_notes=read_notes(company), current=current,
                                   instruction=instruction.strip() or None, provider=provider(),
                                   **args)
    except Exception as e:
        raise HTTPException(502, model_error(e))
    write_atomic(saved, letter)
    return {"letter": read_letter(d, state, bank)}


@app.put("/api/apps/{company}/{name}/cover-letter")
def api_save_letter(company: str, name: str, text: str = Body(..., embed=True)) -> dict:
    """A hand edit. Saved as typed, then checked like a generated one: a figure typed in by
    hand is no more backed by the bank than one the model made up."""
    d = app_dir(company, name)
    if not text.strip():
        raise HTTPException(400, "The letter is empty. Write a new one instead.")
    write_atomic(d / "cover-letter.md", text)
    return {"letter": read_letter(d, read_state(d), load_bank())}


def point_places(bank: dict) -> dict[str, str]:
    """A point id as a person reads it: "Orbita 2", the second point of the Orbita entry."""
    return {b["id"]: f"{i.get('org') or i.get('name') or i['id']} {n + 1}"
            for sec in ("experience", "projects") for i in bank.get(sec) or []
            for n, b in enumerate(i["bullets"])}


@app.post("/api/apps/{company}/{name}/prep")
def api_prep(company: str, name: str) -> dict:
    """Likely interview questions for this application and what he can truthfully say to each."""
    d = app_dir(company, name)
    state, bank = read_state(d), load_bank()
    try:
        out = T.prepare((d / "job.md").read_text(encoding="utf-8"), state["selection"],
                        (state.get("gaps") or {}).get("requirements") or [], bank=bank,
                        company_notes=read_notes(company), provider=provider())
    except ValueError as e:
        raise HTTPException(502, f"The prep cited something that is not in your content, twice: {e}")
    except Exception as e:
        raise HTTPException(502, model_error(e))
    prep = {**out.model_dump(), "made": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    write_atomic(d / "prep.json", json.dumps(prep, indent=2, ensure_ascii=False))
    places = point_places(bank)
    write_atomic(d / "prep.md", T.prep_markdown(prep, state["role"], pretty_company(state["company"]),
                                                lambda s: places.get(s, s)))
    return {"prep": prep}


@app.get("/api/apps/{company}/{name}/prep.md")
def api_prep_md(company: str, name: str) -> FileResponse:
    d = app_dir(company, name)
    if not (d / "prep.md").exists():
        raise HTTPException(404, "no prep yet")
    s = read_state(d)
    return FileResponse(d / "prep.md", media_type="text/markdown",
                        filename=f"{pretty_company(s['company'])} - {s['role']} - interview prep.md")


@app.get("/api/companies/{company}/notes")
def api_notes(company: str) -> dict:
    return {"notes": read_notes(company)}


@app.put("/api/companies/{company}/notes")
def api_set_notes(company: str, notes: str = Body(..., embed=True)) -> dict:
    p = notes_path(company)
    p.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(p, notes)
    return {"notes": notes}


# ---------- the Radar ----------

@app.post("/api/assess")
def api_assess(text: str = Body(..., embed=True)) -> dict:
    """A first read of one pasted posting: is it worth a resume? Nothing is saved."""
    if len(text.strip()) < 120:
        raise HTTPException(400, "Paste the whole posting first.")
    try:
        out = T.assess(text, provider=provider())
    except Exception as e:
        raise HTTPException(502, model_error(e))
    return {"summary": out.summary, "pay": out.pay,
            "requirements": [r.model_dump() for r in out.requirements],
            # a pasted posting usually opens with its title
            "fit": T.fit_verdict(out.requirements, text.strip().splitlines()[0][:150])}


@app.get("/api/radar")
def api_radar() -> dict:
    return R.listing()


@app.post("/api/radar/check")
def api_radar_check(job: str = Body("", embed=True)) -> dict:
    """Fetch every watched board and read what is new. Reports its stages on /api/progress."""
    open_progress(job)
    try:
        summary = R.check(provider=provider(), emit=lambda t: emit(job, t))
    except RuntimeError as e:
        if str(e).startswith("A check is already running"):
            raise HTTPException(409, str(e))
        raise HTTPException(502, model_error(e))
    except Exception as e:
        raise HTTPException(502, model_error(e))
    finally:
        emit(job, None)
    return {**R.listing(), "summary": summary}


@app.post("/api/radar/read")
def api_radar_read(keys: list[str] = Body(...), job: str = Body("")) -> dict:
    """Read chosen postings now: ones the filters set aside, or ones past the per-check cap."""
    open_progress(job)
    try:
        n = R.read(keys, provider=provider(), emit=lambda t: emit(job, t))
    except Exception as e:
        raise HTTPException(502, model_error(e))
    finally:
        emit(job, None)
    return {**R.listing(), "summary": {"read": n}}


# Two at a time: each draft is mostly waiting on the model, and more at once only queues the
# typesetting behind itself while making a provider's rate limit likelier.
DRAFT_AT_ONCE = 2


@app.post("/api/radar/draft")
def api_radar_draft(keys: list[str] = Body(...), job: str = Body("")) -> dict:
    """Draft a résumé for each of these postings, as Tailor would one at a time. One that
    fails is reported and the rest carry on: a posting that will not compile says nothing
    about the next one."""
    open_progress(job)
    store = R.load_store()["postings"]
    todo = [(k, store[k]) for k in dict.fromkeys(keys) if k in store and not store[k].get("app")]
    done, failed = [], []

    def one(n: int, k: str, rec: dict) -> None:
        emit(job, f"Drafting {n} of {len(todo)}: {rec['title']} at {rec.get('company') or rec['board']}")
        try:
            r = create_application(rec.get("company") or rec["board"], rec["title"], R.posting_text(rec),
                                   rec.get("url") or "", job=job, radar=k, live=False)
            done.append(f"{r['company']}/{r['slug']}")
        except HTTPException as e:
            failed.append(f"{rec['title']} at {rec.get('company')}: {e.detail}")
        except Exception as e:
            # Anything else would come out of f.result() below and 500 the whole batch, including
            # the drafts already saved.
            failed.append(f"{rec['title']} at {rec.get('company')}: {e}")

    try:
        with ThreadPoolExecutor(max_workers=DRAFT_AT_ONCE) as ex:
            for f in [ex.submit(one, n, k, rec) for n, (k, rec) in enumerate(todo, 1)]:
                f.result()
    finally:
        emit(job, None)
    return {**R.listing(), "summary": {"drafted": done, "failed": failed}}


@app.get("/api/radar/postings/{key}")
def api_radar_posting(key: str) -> dict:
    rec = R.load_store()["postings"].get(key)
    if rec is None:
        raise HTTPException(404, "no such posting")
    return {**rec, "jd": R.posting_text(rec)}


@app.put("/api/radar/postings/{key}")
def api_radar_set(key: str, dismissed: bool = Body(..., embed=True)) -> dict:
    def mark(s):
        if key not in s["postings"]:
            raise HTTPException(404, "no such posting")
        s["postings"][key]["dismissed"] = dismissed
    R.update(mark)
    return R.listing()


@app.put("/api/radar/opened")
def api_radar_opened() -> dict:
    """The Radar was looked at: what is new is counted from here."""
    at = R.now()
    R.update(lambda s: s.update(opened=at))
    return {"opened": at}


@app.put("/api/radar/watch")
def api_radar_watch(watch: dict = Body(...)) -> dict:
    try:
        R.save_watch(watch)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return R.listing()


@app.get("/api/radar/detect")
def api_radar_detect(q: str) -> list[dict]:
    """Boards that may be this company's. Proposes only; nothing is watched until saved."""
    if not q.strip():
        raise HTTPException(400, "Name a company, or paste a link to its jobs page.")
    return B.detect(q)
