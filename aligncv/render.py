"""Bank loading, source validation, and selection -> .tex -> PDF."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import yaml
from uuid import uuid4

from jinja2 import Environment, FileSystemLoader

ROOT = Path(__file__).resolve().parent.parent
BANK_PATH = ROOT / "content.yaml"
# Prefer a repo-local tectonic binary (see README) so no env var is needed day to day.
_LOCAL_TECTONIC = ROOT / "tectonic"
TECTONIC = os.environ.get("TECTONIC") or (str(_LOCAL_TECTONIC) if _LOCAL_TECTONIC.exists() else "tectonic")

# One regex pass, not sequential .replace() calls: the replacements themselves
# contain \ and {}, so a second pass would escape the escapes.
_TEX_MAP = {
    "\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#",
    "_": r"\_", "{": r"\{", "}": r"\}",
    "~": r"\textasciitilde{}", "^": r"\textasciicircum{}",
}
_TEX_RE = re.compile("[" + re.escape("".join(_TEX_MAP)) + "]")

_env = Environment(
    loader=FileSystemLoader(Path(__file__).parent / "templates"),
    variable_start_string="<<", variable_end_string=">>",
    block_start_string="<%", block_end_string="%>",
    comment_start_string="<#", comment_end_string="#>",
    trim_blocks=True, lstrip_blocks=True,
)


def load_bank(path: Path | None = None) -> dict:
    bank = yaml.safe_load((path or BANK_PATH).read_text(encoding="utf-8"))
    return normalise_bullets(bank)


def normalise_bullets(bank: dict) -> dict:
    """Every point is {id, text}. A bare string gets a positional id so a hand-edited
    content.yaml still loads; saving through the app gives it a stable one."""
    for section in ("experience", "projects"):
        for item in bank.get(section) or []:
            item["bullets"] = [
                b if isinstance(b, dict) else {"id": f"{item['id']}.{n}", "text": b}
                for n, b in enumerate(item.get("bullets") or [])
            ]
    return bank


def new_bullet_id(item_id: str, taken: set[str]) -> str:
    while True:
        candidate = f"{item_id}.{uuid4().hex[:4]}"
        if candidate not in taken:
            return candidate


def fold_hyphens(s: str) -> str:
    """U+2010 and U+2011 ARE hyphens, so folding them to ASCII loses nothing, and an ATS
    searching "non-blocking" never matches the "non\u2011blocking" a model writes.

    En and em dashes are deliberately not folded: project_heading separates a project's
    context with an en dash.
    """
    return s.replace("\u2010", "-").replace("\u2011", "-")


def escape_tex(s: str) -> str:
    # A bare " is a closing quote in TeX, so "Scout" came out as ”Scout” in the employer's PDF.
    s = fold_hyphens(s)
    s = re.sub(r'"([^"]*)"', r"``\1''", s)
    s = s.replace('"', "''")
    return _TEX_RE.sub(lambda m: _TEX_MAP[m.group()], s)


def _esc(obj):
    if isinstance(obj, str):
        return escape_tex(obj)
    if isinstance(obj, list):
        return [_esc(v) for v in obj]
    if isinstance(obj, dict):
        # Keys too, not just values. A skills group name is free text the model writes, and
        # a group called "ML & AI" put a bare & into \textbf{...} — LaTeX read it as an
        # alignment tab and the compile died. Structural keys ("name", "bullets") pass
        # through escape_tex unchanged, so this costs nothing and closes the whole class.
        return {escape_tex(k) if isinstance(k, str) else k: _esc(v) for k, v in obj.items()}
    return obj


def bullet_index(bank: dict) -> dict[str, str]:
    """Map a point's stable id to its text in the bank."""
    return {b["id"]: b["text"] for section in ("experience", "projects")
            for item in bank.get(section) or [] for b in item["bullets"]}


def bullet_owner(bank: dict) -> dict[str, str]:
    """Map a point's id to the entry it belongs to."""
    return {b["id"]: item["id"] for section in ("experience", "projects")
            for item in bank.get(section) or [] for b in item["bullets"]}


_NUMBER = re.compile(r"\d[\d,.]*")


def numbers_in(text: str) -> set[str]:
    """Every number in a string, normalised so 1,000 and 1000 compare equal."""
    out = set()
    for raw in _NUMBER.findall(text):
        n = raw.replace(",", "").rstrip(".")
        if n:
            out.add(n.rstrip("0").rstrip(".") if "." in n else n)
    return out


def tech_vocabulary(bank: dict) -> set[str]:
    """Every technology the bank names anywhere, as a closed vocabulary.

    Closed on purpose: the question is never "is this a real technology" but "is this one of
    his". Two-character names are left out because "Go" and "C" appear inside ordinary words
    and sentences, and a false rejection throws away a whole paid-for draft.
    """
    terms = {t for items in (bank.get("skills") or {}).values() for t in items}
    for p in bank.get("projects") or []:
        terms.update(p.get("tech") or [])
    return {t for t in terms if len(t) > 2}


def tech_in(text: str, vocabulary: set[str]) -> set[str]:
    """Which of those names this text actually claims. Whole words, case as written."""
    return {t for t in vocabulary if re.search(rf"(?<![\w.+#-]){re.escape(t)}(?![\w+#-])", text)}


def validate_sources(selection: dict, bank: dict) -> None:
    """Every emitted bullet must cite a real bank bullet; every skill must exist in the bank.

    This is what stops the model inventing a project, a metric, or a technology.
    """
    known = bullet_index(bank)
    owner = bullet_owner(bank)
    # Every entry declares its own stack, jobs included. Read it off the bank: the
    # selection's own `tech` exists on projects only, so an experience bullet was held
    # to whatever its cited points happened to spell out. Orbita lists Docker and says
    # "containerized with Docker" in one point, and naming it in another was rejected.
    by_id_tech = {i["id"]: i.get("tech") or []
                  for sec in ("experience", "projects") for i in bank.get(sec) or []}
    # Same for numbers: the entry's own name and subtitle are what the bank calls it, not a
    # claim. "Infinite Match-3 Engine" made "match-3" in a bullet fail as an invented 3.
    by_id_label = {i["id"]: f"{i.get('name') or ''} {i.get('subtitle') or ''}"
                   for sec in ("experience", "projects") for i in bank.get(sec) or []}
    vocabulary = tech_vocabulary(bank)
    ids = {s: {i["id"] for i in bank.get(s) or []} for s in ("experience", "projects")}
    ids["education"] = {e["id"] for e in bank.get("education") or []}

    for eid in selection.get("education") or []:
        if eid not in ids["education"]:
            raise ValueError(f"unknown education id: {eid!r}")

    for section in ("experience", "projects"):
        for item in selection.get(section) or []:
            if item["id"] not in ids[section]:
                raise ValueError(f"unknown {section} id: {item['id']!r}")
            if not (item.get("bullets") or []):
                # LaTeX's itemize refuses an empty list, so this would fail at compile time
                # with an error nobody can read.
                raise ValueError(f"{item['id']!r} has no points; remove the entry instead")
            for b in item["bullets"]:
                srcs = b.get("sources") or []
                if not srcs:
                    raise ValueError(f"bullet in {item['id']!r} cites no source: {b.get('text', '')[:60]!r}")
                for src in srcs:
                    if src not in known:
                        raise ValueError(
                            f"bullet in {item['id']!r} cites unknown source {src!r}: {b.get('text', '')[:60]!r}"
                        )
                    if owner[src] != item["id"]:
                        raise ValueError(f"bullet source {src!r} does not belong to item {item['id']!r}")

                # A number that is not in the sources is a new claim, however plausible it
                # looks. This is the one part of the honesty rule that is arithmetic rather
                # than instruction, so it is the one part that cannot be talked out of.
                cited_text = " ".join(known[s] for s in srcs)
                supported = numbers_in(cited_text) | numbers_in(by_id_label.get(item["id"], ""))
                invented = numbers_in(b.get("text", "")) - supported
                if invented:
                    raise ValueError(
                        f"{item['id']}: {', '.join(sorted(invented))} "
                        f"{'is' if len(invented) == 1 else 'are'} not in the points this cites"
                    )

                # Rewording is the point of the tool, and this is what keeps it honest: a
                # technology named in a bullet has to be named in what that bullet cites, or
                # in the item's own stack. Claiming a tool you touched once is the failure
                # that surfaces in an interview, so it is checked rather than instructed.
                allowed = (tech_in(cited_text, vocabulary) | set(item.get("tech") or [])
                           | set(by_id_tech.get(item["id"], [])))
                claimed = tech_in(b.get("text", ""), vocabulary) - allowed
                if claimed:
                    raise ValueError(
                        f"{item['id']}: {', '.join(sorted(claimed))} "
                        f"{'is' if len(claimed) == 1 else 'are'} not in the points this cites"
                    )

    bank_context = {i["id"]: i.get("context") or "" for i in bank.get("projects") or []}
    for item in selection.get("projects") or []:
        # A label may lose words, never gain one: "TT AI Bootcamp" from "TT AI Bootcamp Capstone".
        added = (set(re.findall(r"\w+", (item.get("context") or "").casefold()))
                 - set(re.findall(r"\w+", bank_context.get(item["id"], "").casefold())))
        if added:
            raise ValueError(f"context on project {item['id']!r} adds {', '.join(sorted(added))}, "
                             "which its context in the bank does not say")
        bank_tech = set(by_id_tech.get(item["id"], []))
        for tech in item.get("tech") or []:
            if tech not in bank_tech:
                raise ValueError(f"tech {tech!r} is not listed on project {item['id']!r}")

    bank_skills = {s for group in (bank.get("skills") or {}).values() for s in group}
    for group, items in (selection.get("skills") or {}).items():
        for s in items:
            if s not in bank_skills:
                raise ValueError(f"skill {s!r} is not in the bank")


def full_selection(bank: dict) -> dict:
    """Everything in the bank, for the no-LLM render check."""
    return {
        "education": [e["id"] for e in bank["education"]],
        "experience": [
            {"id": i["id"], "bullets": [{"text": b["text"], "sources": [b["id"]]}
                                        for b in i["bullets"]]}
            for i in bank["experience"]
        ],
        "projects": [
            {"id": i["id"], "context": i.get("context") or "", "tech": (i.get("tech") or [])[:4],
             "bullets": [{"text": b["text"], "sources": [b["id"]]}
                         for b in i["bullets"]]}
            for i in bank["projects"]
        ],
        "skills": bank["skills"],
    }


# Contexts the page leaves out. "Hackathon" tells a reader the project was built against a clock
# and judged; "Coursework" tells them it was homework, which reads like a second-year student's
# resume (Deniz, 11 Oct), and "Personal" says nothing a project heading does not already say.
# The bank keeps them, so the model still knows what each project was.
UNPRINTED_CONTEXTS = {"coursework", "personal"}


def project_heading(p: dict, context: str | None = None) -> str:
    """One bold line: "BEACON - Alert Routing & Incident Timeline - Hackathon".

    `context` is this resume's label when it trims the bank's; None prints the bank's.
    """
    title = " - ".join(x for x in (p.get("name"), p.get("subtitle")) if x)
    context = ((p.get("context") or "") if context is None else context).strip()
    return f"{title} \u2013 {context}" if context and context.lower() not in UNPRINTED_CONTEXTS else title


def render_tex(selection: dict, bank: dict) -> str:
    validate_sources(selection, bank)
    # Experience is reverse-chronological on every resume, so it follows bank order rather
    # than whatever the model or a hand edit produced. Projects stay relevance-ordered.
    order = {i["id"]: n for n, i in enumerate(bank["experience"])}
    selection = {**selection,
                 "experience": sorted(selection.get("experience") or [],
                                      key=lambda i: order.get(i["id"], 99))}
    by_id = {s: {i["id"]: i for i in bank.get(s) or []}
             for s in ("education", "experience", "projects")}

    pr = bank["profile"]
    # Join only the fields that exist: hardcoded separators left a dangling " | " otherwise.
    line1 = [f"\\href{{mailto:{pr['email']}}}{{{escape_tex(pr['email'])}}}" if pr.get("email") else "",
             escape_tex(pr.get("phone") or "")]
    line2 = [escape_tex(pr.get("location") or ""),
             f"\\href{{https://{pr['github']}}}{{\\underline{{{escape_tex(pr['github'])}}}}}" if pr.get("github") else "",
             f"\\href{{https://{pr['linkedin']}}}{{{escape_tex(pr['linkedin'])}}}" if pr.get("linkedin") else ""]

    ctx = {
        "profile": bank["profile"],
        "education": [by_id["education"][e] for e in selection.get("education") or []],
        "experience": [
            {**by_id["experience"][i["id"]], "bullets": [b["text"] for b in i["bullets"]]}
            for i in selection.get("experience") or []
        ],
        "projects": [
            {**by_id["projects"][i["id"]],
             "bullets": [b["text"] for b in i["bullets"]],
             "heading": project_heading(by_id["projects"][i["id"]], i.get("context")),
             "tech": ", ".join(i.get("tech") or by_id["projects"][i["id"]].get("tech") or [])}
            for i in selection.get("projects") or []
        ],
        "skills": {g: ", ".join(v) for g, v in (selection.get("skills") or {}).items()},
    }
    out = _esc(ctx)
    sep = "\\,\u00b7\\,"                                     # middot with thin spaces
    out["contact_line1"] = sep.join(x for x in line1 if x)   # already escaped
    out["contact_line2"] = sep.join(x for x in line2 if x)
    return _env.get_template("jake.tex.j2").render(**out)


def compile_pdf(tex: str, outdir: Path, *, warnings: list[str] | None = None) -> tuple[Path, int]:
    """Write resume.tex, compile with tectonic, return (pdf path, page count).

    Pass `warnings` to collect tectonic's overfull/underfull box complaints, which are how
    LaTeX reports text running past the margin. Tectonic writes no log file, so they are
    otherwise only on a stream this function consumes and drops.
    """
    outdir.mkdir(parents=True, exist_ok=True)
    tex_path = outdir / "resume.tex"
    tex_path.write_text(tex, encoding="utf-8")

    exe = shutil.which(TECTONIC)
    if exe is None:
        raise RuntimeError(
            f"{TECTONIC!r} not found. Grab a release binary from "
            "github.com/tectonic-typesetting/tectonic/releases and set TECTONIC=/path/to/tectonic"
        )
    try:
        # The first run fetches packages over the network; without a timeout a captive portal
        # hangs the request forever and the browser just sits on "Working on it".
        proc = subprocess.run(
            [os.path.abspath(exe), "-X", "compile", "--outdir", str(outdir), str(tex_path)],
            capture_output=True, text=True, cwd=outdir, timeout=180,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(
            "tectonic did not finish within 180s. Its first run downloads LaTeX packages — "
            "check your connection, then try again."
        )
    if warnings is not None:
        warnings.extend(l.strip() for l in (proc.stdout + proc.stderr).splitlines()
                        if "verfull" in l)

    pdf = outdir / "resume.pdf"
    if proc.returncode != 0 or not pdf.exists():
        # Font-resolution chatter on a cold cache is far longer than any tail window, so
        # surface tectonic's own error lines rather than the last N characters.
        lines = [l for l in proc.stderr.splitlines() if l.startswith("error:")]
        raise RuntimeError("tectonic failed:\n" + ("\n".join(lines) or proc.stderr[-2000:]))

    from pypdf import PdfReader
    return pdf, len(PdfReader(str(pdf)).pages)


def bottom_gap_fraction(pdf_path: Path) -> float:
    """How much of the last page sits empty below the lowest line of text, as a 0..1
    fraction of page height. Mirrors the font-size probe in test_render.py: pypdf's
    visitor_text hands back each run's text matrix (tm) and the graphics matrix (cm)
    in force when it was drawn. tm alone is offset from the page's own origin — the
    template's content stream sets a constant translate-to-margin cm once, and every
    line's tm is relative to that — so the two must be composed to get a baseline
    position in actual page coordinates."""
    from pypdf import PdfReader

    page = PdfReader(str(pdf_path)).pages[-1]
    lowest = [None]

    def visit(text, cm, tm, font_dict, font_size):
        if not text.strip():
            return
        # Baseline origin (0, 0) of the text space, carried through tm then cm.
        y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
        if lowest[0] is None or y < lowest[0]:
            lowest[0] = y

    page.extract_text(visitor_text=visit)
    if lowest[0] is None:                 # a blank page counts as entirely empty
        return 1.0
    bottom = float(page.mediabox.lower_left[1])
    height = float(page.mediabox.height)
    return max(0.0, (lowest[0] - bottom) / height)


if __name__ == "__main__":
    import sys

    bank = load_bank()
    out = ROOT / "build"
    pdf, pages = compile_pdf(render_tex(full_selection(bank), bank), out)
    print(f"{pdf} ({pages} pages)")
    if "--all" not in sys.argv:
        print("note: rendered the entire bank; expect >1 page here.")
