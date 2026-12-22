"""The one LLM call. Generation and refinement are the same code path."""
from __future__ import annotations

import json
import os
import re
import unicodedata
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, model_validator

from aligncv import pack
from aligncv.render import (ROOT, bullet_index, bullet_owner, fold_hyphens, load_bank, numbers_in,
                            render_tex, tech_in, tech_vocabulary, validate_sources)

load_dotenv(ROOT / ".env")

PROVIDER = os.environ.get("ALIGNCV_PROVIDER", "anthropic")
ANTHROPIC_MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-opus-5")
OPENAI_MODEL = os.environ.get("OPENAI_MODEL", "gpt-6-sol")
FAST_ANTHROPIC_MODEL = os.environ.get("FAST_ANTHROPIC_MODEL", "claude-haiku-4-5")
# Luna reads a pasted posting in 2.9 s against gpt-5-mini's 15.1 s (8 saved postings, same
# company and role on all 8), at under half the price. Someone is watching the paste field.
FAST_OPENAI_MODEL = os.environ.get("FAST_OPENAI_MODEL", "gpt-6-luna")
# OpenRouter speaks the OpenAI API, so it runs through the OpenAI path with its own key and URL.
# Same models as the OpenAI defaults: switching where the bill goes must not switch the model.
OPENROUTER_MODEL = os.environ.get("OPENROUTER_MODEL", "openai/" + OPENAI_MODEL)
FAST_OPENROUTER_MODEL = os.environ.get("FAST_OPENROUTER_MODEL", "openai/" + FAST_OPENAI_MODEL)
OPENROUTER_URL = "https://openrouter.ai/api/v1"
# How hard the model thinks before answering, which is almost all of the wait and the bill.
# Measured on one posting: low and medium produced the same nine requirements with the same
# required/met flags, for 55s against 170s and 3.9k output tokens against 9.1k.
EFFORT = os.environ.get("ALIGNCV_EFFORT", "low")


# ---------- schema ----------

class Bullet(BaseModel):
    text: str
    sources: list[str]  # e.g. ["orbita.0", "orbita.1"] when two bank bullets are merged
    # What the bullet is about ("retail chatbot"), so bullets about one thing print together.
    # Asking for that in the prompt was not enough: 6 of 68 drafts put the document Q&A agent
    # between two retail chatbot bullets. The model names it, the code does the grouping.
    about: str = ""


class ExperienceItem(BaseModel):
    id: str
    bullets: list[Bullet]


class ProjectItem(BaseModel):
    id: str
    # The label after the project's name on the page ("TT AI Bootcamp Capstone"). Words may be
    # dropped from the bank's own, never added: "remove the capstone label" was refused when
    # the page could only print the bank's context as written.
    context: str
    tech: list[str]
    bullets: list[Bullet]


class SkillGroup(BaseModel):
    # A list rather than a dict: free-form object keys are awkward in strict JSON schema.
    group: str
    items: list[str]


class Selection(BaseModel):
    education: list[str]
    experience: list[ExperienceItem]
    projects: list[ProjectItem]
    skills: list[SkillGroup]


class Reason(BaseModel):
    """One claim about the shape of this draft, shown as a card."""
    title: str    # a short claim, e.g. "Orbita leads the sheet"
    detail: str   # one or two sentences backing it


class Requirement(BaseModel):
    """One thing the posting actually asks for, and whether the bank can back it."""
    text: str        # the requirement in the posting's own terms, one short line
    hard: bool       # stated as required, not "nice to have"
    # "partial": part of a compound line is backed, or the bank shows clearly transferable
    # experience. "Mastery of TensorFlow, PyTorch, Theano, CNTK" with a PyTorch project failed on
    # its weakest part when this was a bool.
    met: Literal["met", "partial", "unmet"]
    evidence: str    # which entry backs it, or why nothing does
    # false for what no resume can evidence: a disposition ("passion for our game") or a general
    # craft or industry claim ("maintainable code, SOLID", "understanding of mobile gaming").
    # No default: a default leaks into the strict JSON schema sent to the model. Old files that
    # predate the field are filled in by _legacy below instead.
    checkable: bool
    # true for a condition on who can be hired rather than what they can do: where they must be
    # based, a work permit, graduation status, completed military service. Pass or fail, so one
    # unmet rules the job out: "Based in Greece" was a caveat beside "familiarity with A/B tests".
    eligibility: bool
    # true when the role is built around this: the posting's title or summary turns on it, so the
    # job cannot be done without it. Arabic for a "multilingual NLP" role marked "Worth applying,
    # with a caveat" as one gap beside A/B testing. Unmet and hard, it rules the job out.
    core: bool

    @model_validator(mode="before")
    @classmethod
    def _legacy(cls, v):
        # state.json files saved before partial existed hold a boolean met and may lack checkable;
        # reads before 11 Oct lack eligibility, and before 14 Oct core; both are scored as they were
        if isinstance(v, dict):
            v = dict(v)
            if v.get("met") is True:
                v["met"] = "met"
            elif v.get("met") is False:
                v["met"] = "unmet"
            v.setdefault("checkable", True)
            v.setdefault("eligibility", False)
            v.setdefault("core", False)
        return v


class Gaps(BaseModel):
    requirements: list[Requirement]
    keywords_absent: list[str]


# "3+ years", "minimum 5 years", "2-4 yrs", "en az 3 yıl", "3 yıl ve üzeri", "three years".
_NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
            "eight": 8, "nine": 9, "ten": 10, "bir": 1, "iki": 2, "uc": 3, "dort": 4, "bes": 5,
            "alti": 6, "yedi": 7, "sekiz": 8, "dokuz": 9, "on": 10}
_YEARS = re.compile(r"(?<![\w.])(\d{1,2}|" + "|".join(_NUMBERS) + r")\s*\+?\s*(?:(?:-|–|to)\s*\d{1,2}\s*\+?\s*)?"
                    r"(?:years?|yrs?|yil(?:lik)?)(?![a-z])")
# A hard line asking for this many years, not met, is a job for someone further along, however
# well the rest fits. Checked on the first search's 82 reads: 19 of the 30 "worth applying, with a
# caveat" asked for 3 years or more (one for 7), and the caveat told a new graduate to apply.
TOO_MANY_YEARS = 3


def years_asked(text: str) -> int:
    """The fewest years of experience a requirement line asks for, or 0 when it names none."""
    folded = unicodedata.normalize("NFKD", text.replace("ı", "i").replace("İ", "I").lower())
    folded = "".join(c for c in folded if not unicodedata.combining(c))
    found = [int(m) if m.isdigit() else _NUMBERS[m] for m in _YEARS.findall(folded)]
    return min(found) if found else 0


def fit_verdict(reqs: list[Requirement], title: str = "") -> dict:
    """Counted, not guessed. No percentage — the method is not that precise.

    This is the one thing a subscription product will never tell you: don't bother.
    `title` is the posting's: a role titled junior or new grad that still asks for years is
    not treated as too senior, since the title says who they will take.
    """
    # Scored on what a resume can actually show. A posting asking for passion for its game,
    # strong communication and close collaboration was counting three unmet hard requirements
    # against a bank that could never have backed them, and the verdict came out "don't bother"
    # on a job whose only real gap was one engine. They stay in the list — they are what the
    # posting says — but they are not evidence anyone can produce on paper.
    reqs = [r for r in reqs if r.checkable]
    total = len(reqs)
    met = sum(1 for r in reqs if r.met == "met")
    partial = sum(1 for r in reqs if r.met == "partial")
    # Partial is never a hard gap: "TensorFlow, PyTorch, Theano, CNTK" with a PyTorch project
    # told him to skip a job he could do.
    hard_unmet = [r.text for r in reqs if r.hard and r.met == "unmet"]
    if not total:
        return {"met": 0, "partial": 0, "total": 0, "hard_unmet": [], "headline": "Not enough to judge",
                "advice": "The posting does not state its requirements clearly enough to score."}

    # "Under half met" counts a partial as half, for this comparison only. Compared doubled so
    # it stays integer.
    under_half = met * 2 + partial < total
    junior = re.search(r"(?i)\b(junior|jr|new grad|graduate|entry|yeni mezun)\b", title or "")
    # Partial counts too: gpt-6-sol scored "at least 5 years of professional full-stack experience"
    # partial on two internships, and the posting came out "Good fit". Years are not a skill a
    # project can half show; short of them is short.
    seniority = [r.text for r in reqs if r.hard and r.met != "met" and years_asked(r.text) >= TOO_MANY_YEARS]
    # Before seniority: no conversation gets around where they must be based, and a junior title
    # does not change it. Partial counts as unmet, as with years: half based in Greece is not.
    ineligible = [r.text for r in reqs if r.eligibility and r.met != "met"]
    # Unmet only: partial is transferable experience, which a conversation can work with.
    core_unmet = [r.text for r in reqs if r.core and r.hard and r.met == "unmet"]
    if ineligible:
        headline, advice = "Not eligible", (
            f"They need {short_gap(ineligible[0])}, and your profile does not meet it. "
            "Skip it: this is a condition on who they can hire, not a skill to talk your way around."
        )
    elif core_unmet:
        headline, advice = "Weak fit", (
            f"The role is built around {short_gap(core_unmet[0])}, and you do not have it. "
            "Everything else may hold, but this is the one thing they are hiring for."
        )
    elif seniority and not junior:
        headline, advice = "Too senior", (
            f"They ask for {short_gap(seniority[0])}, and your experience does not reach it. "
            "Skip it unless you know someone there, or the team says it would take a new graduate."
        )
    elif len(hard_unmet) >= 2 and under_half:
        headline, advice = "Weak fit", (
            "You do not meet " + gap_phrases(hard_unmet) + ", and they are stated as required. "
            "Your time is probably better spent elsewhere unless you know someone there."
        )
    elif hard_unmet:
        headline, advice = "Worth applying, with a caveat", (
            "Everything holds except " + gap_phrases(hard_unmet) +
            ". Be ready to say what you would do about that in the first conversation."
        )
    elif met == total:
        headline, advice = "Strong fit", "You can back every requirement they state. Apply."
    elif met * 2 < total:
        # Partial is never a hard gap, so a posting backed mostly in part used to come out "Good
        # fit": gpt-6-sol scored one 0 met, 4 partial of 4. Nothing is missing outright, but that
        # is not what "good" tells him.
        headline, advice = "A stretch", (
            f"Nothing they require is missing outright, but only {met} of {total} is fully "
            f"backed and {partial} only in part. Expect the interview to probe the partial ones."
        )
    else:
        headline, advice = "Good fit", (
            "The hard requirements are covered; what is missing was listed as preferred."
        )
    return {"met": met, "partial": partial, "total": total, "hard_unmet": hard_unmet,
            "headline": headline, "advice": advice}


def short_gap(text: str, cap: int = 60) -> str:
    """The first clause of a requirement. Pasted whole, "Strong skills in writing maintainable,
    scalable, modular code, with knowledge of SOLID" made the advice a paragraph of other
    people's sentences."""
    head = re.split(r",|;| such as | including |\(", text, maxsplit=1)[0].strip()
    if len(head) > cap:
        head = head[:cap].rsplit(" ", 1)[0].rstrip(" ,;:-") + "..."
    return head or text.strip()


def gap_phrases(items: list[str], limit: int = 3) -> str:
    """At most the first three, shortened, then "and N more"."""
    shown = [short_gap(t) for t in items[:limit]]
    if len(items) > limit:
        return ", ".join(shown) + f" and {len(items) - limit} more"
    return listwords(shown)


def listwords(items: list[str]) -> str:
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    return ", ".join(items[:-1]) + " and " + items[-1]


class ReserveItem(BaseModel):
    """Something the model would add next if the page runs short. See aligncv/pack.py."""
    section: Literal["experience", "projects"]
    id: str               # an entry on the page (one more bullet) or one that is not (2-3 bullets)
    tech: list[str]       # a new project's stack; [] otherwise
    bullets: list[Bullet]
    why: str              # a few words, shown on the card when it is used


class Tailored(BaseModel):
    selection: Selection
    reserve: list[ReserveItem]
    reasons: list[Reason]
    gaps: Gaps
    reply: str
    company_note: str  # "" when there is nothing durable worth recording


# A version number or a generic part after a term: "Python 3.x", "Python Standard Library",
# "Rust programming language". A recruiter searching for either finds the resume saying "Python".
_TERM_TAIL = re.compile(r"(?:\s+(?:v?\d+(?:\.\d+)*(?:\.x)?\+?|standard library|stdlib|"
                        r"programming language|language|framework|editor|ecosystem))+$",
                        re.IGNORECASE)


def drop_present_keywords(keywords: list[str], selection: dict, bank: dict) -> list[str]:
    """Leave out the 'missing' terms the page already says, give or take a version or a generic part.

    The model reads the posting's exact strings, so a page with Python on it was told it lacked
    "Python 3.x" and "Python Standard Library". Checked against the rendered page, since a
    term can sit in a heading or a tech line as well as in a bullet.
    """
    page = render_tex(selection, bank).replace("\\", "")      # LaTeX escapes: C\#, R\&D
    def on_page(term: str) -> bool:
        core = _TERM_TAIL.sub("", term.strip())
        return bool(core) and re.search(r"(?<!\w)" + re.escape(core) + r"(?!\w)", page, re.IGNORECASE) is not None
    return [k for k in keywords if not on_page(k)]


def to_selection_dict(sel: Selection) -> dict:
    d = sel.model_dump()
    for item in (*d["experience"], *d["projects"]):
        for b in item["bullets"]:
            if not b["about"]:
                del b["about"]                 # a bullet with nothing to group by stays as it was
    d["skills"] = {g["group"]: g["items"] for g in d.pop("skills")}
    return d


# ---------- prompt ----------

# What counts as a requirement and how to score it, shared word for word by the full draft and
# the Radar's first read (assess, below). Two copies would drift, and then the Radar would call a
# posting a good fit that the draft calls weak, for no reason but an edit made to one of them.
REQUIREMENT_RULES = """\
- `gaps.requirements`: EVERY requirement the posting actually states, one short line each in the
  posting's own terms. A requirement is what the applicant must bring, not what the job will
  have them do. When the posting has a section saying what it wants in the applicant
  (requirements, qualifications, key competencies, what you'll bring, who you are, desired
  skills, Aranan Nitelikler), take the requirements from that section and leave the duties
  section (responsibilities, what you'll do, the impact you'll make, your role, Görev Tanımı)
  out: "work with stakeholders to identify AI use cases" or "contribute to strategy by staying
  up to date with trends" is the job, not a bar to clear. Only when a posting has no such
  section do its duties stand in for requirements. A condition stated anywhere else in the
  posting still counts: where the applicant must be based, the languages, a work permit. `hard` is true when the posting states it as required rather than preferred.
  A line printed under a requirements heading is REQUIRED unless the posting itself softens it with
  words like "nice to have", "preferred", "a plus", "an advantage", "bonus" or "ideally". Being
  listed last, or being something the applicant lacks, does not make a requirement optional.
  When the posting is ambiguous, `hard` is true: calling a real requirement optional tells the applicant to
  apply for a job they cannot do, which costs them far more than an over-strict verdict does.
  `checkable` is false when the requirement is something no resume can show: a disposition
  (passion for a product or a genre, strong communication, being a team player, collaborating
  closely, eagerness to learn, a good attitude, ownership, influence, judgment of any kind,
  balancing trade-offs, comfort with ambiguity or 0→1 work, shipping fast, driving adoption,
  working with stakeholders) or a general craft or industry claim (writing
  clean, maintainable or modular code, SOLID, design patterns in general, comfort with git or
  version control, understanding of an industry such as mobile gaming, FPS or LiveOps). A resume
  shows these only implicitly, if at all, so scoring them unmet tells the applicant to skip a job they
  could do. Keep them in the list, because they are what the posting says; they are scored out of the
  fit verdict. `met` is "unmet" for anything not checkable. Checkable means a named tool,
  language or framework, a degree, a number of years, or a concrete domain or deliverable
  ("shipped a mobile game", "large dataset preprocessing"), and a soft-sounding line the posting
  ties to something concrete is checkable too. The concrete part has to be a tool, technique or
  deliverable a resume could name: "judgment balancing accuracy, cost, complexity and speed"
  names qualities to weigh, not something built, so it stays a disposition.
  `eligibility` is true when the line is a condition on who can be hired rather than on what
  they can do: where they must be based or able to work on-site, a work permit or citizenship,
  graduation status or date ("pursuing your 4th year", "graduating by June 2027"), completed
  military service, a driving licence or clearance. Skills, years and degrees are not
  eligibility. Check it against the profile and education: location, availability, military
  status and graduation dates there are evidence like any entry.
  An eligibility line is pass or fail, so its `met` is "met" or "unmet", never "partial": code
  reads partial as a fail, and one fail rules the whole job out. "unmet" only when the profile
  or education contradicts the condition (based in another city, graduating after the date
  asked). A detail the posting leaves out, or one the profile does not spell out, is not a
  contradiction: summer on-site days with no city named, against a profile that works on-site
  in Istanbul, is "met", and so is full-time availability for someone whose profile says they
  can work five days a week. Say in `evidence` what was left unstated.
  `core` is true when the role is built around the line: the title or purpose of the job turns
  on it, so it cannot be done without it. A language the work is done in ("multilingual NLP"
  with Arabic proficiency), the main language or platform the job is named for. A tool among
  several, a supporting skill and a preferred line are not core. Few lines in a posting are:
  usually none, rarely more than two.
  `met` has three values. "met" only when something in the bank genuinely backs it. "partial"
  when part of a compound line is backed, or the bank shows clearly transferable experience in
  the same area. For example, "Mastery of TensorFlow, PyTorch, Theano, Microsoft Cognitive
  Toolkit" with a PyTorch project is "partial", and "Experience in large dataset analysis and
  preprocessing" with several ML projects that clean and load data is "partial". "unmet" when
  nothing overlaps. Partial is for evidence that genuinely overlaps, not for a kind word: wanting
  to learn something is still "unmet", and a different named tool is still "unmet" (Unity is not
  Godot, React is not Vue). Do not use "partial" to soften a real gap. The overlap must be the
  same kind of work, not a loosely related task: monitoring a backend's SLOs is not partial
  evidence of MLOps, and comparing two databases is not partial evidence of AI research.
  A line that names options rather than a set is "met" by any one of them. "such as", "like",
  "e.g.", "for example", "or", "and/or", "one of" and "any of" mark the named tools as examples
  of what is wanted, not a checklist: "Experience with tools such as Firebase, BigQuery, Looker,
  Tableau" with Tableau in the bank is "met", and so is "SQL databases like MySQL and PostgreSQL"
  with a PostgreSQL project. "or similar", "or equivalent" and "or another X" accept a tool of the
  same kind doing the same job (Prefect for Airflow), never a loosely related one: a job queue or
  an agent framework is not a data-pipeline orchestrator. A line that joins its parts with "and",
  or asks for mastery of each ("Proficiency with Docker and Kubernetes", "Mastery of TensorFlow,
  PyTorch, Theano"), still needs every part, and is "partial" when only some are backed.
  Where the applicant must be based, days on-site, relocation and travel are checked against the
  profile's location and availability: on-site work in the city the profile says they live in and
  can work in is "met", and so is a travel condition the profile clears.
  `evidence` names the entry that backs it, or says in a few words why nothing does, and for a
  partial says which part is backed. Do not pad the list and do not omit an awkward one: this
  list is what tells Deniz whether to apply at all, and flattering it wastes their time.
"""


RULES = """\
You tailor Deniz Örnek's one-page resume to a specific job description. You are rendering into
Jake's LaTeX template, in this section order: Education, Skills, Experience, Projects.

THE ONE HARD RULE — you may not introduce facts.
- Every bullet you emit must cite, in `sources`, the `id` of each bank point it is derived from.
  The ids are given with the points below — copy them exactly. A bullet with no valid source is
  rejected by a validator and the whole response is thrown away.
- You MAY reword a bullet to mirror the job description's vocabulary, and you MAY merge two or
  three bank bullets from the SAME item into one denser bullet (cite all of them) — that is
  Deniz's usual style.
- You MAY NOT invent a project, a number, a metric, a client, a date, or a technology.
  If the job wants something Deniz has not done, that belongs in `gaps.missing`, never in a bullet.
- `tech` for a project must be a subset of that project's tech in the bank. Skills must be a
  subset of the bank's skills. Bullets may only cite sources belonging to their own item.
- `context` for a project is the label printed after its name. Copy the bank's `context` as
  written unless Deniz asks to change it. You may drop words from it ("TT AI Bootcamp Capstone"
  to "TT AI Bootcamp") or empty it to leave the label off, never add a word.
- The never-claim list below limits what you may say. It is not a source: never put a word from
  it into a bullet ("synthetic", "solo", "one day"). If a bank point would read as one of those
  claims without a qualifier, cut the point or reword it within what it says, and tell Deniz in
  `reply` that the qualifier belongs in the bank point itself.

NEVER CLAIM — these are corrections Deniz already made once. Reintroducing one is a serious error:
{never_claim}

FITTING ONE PAGE
- Roughly: 2-3 experience entries at 3 bullets each, 2-3 projects at 2-3 bullets each, 4-5
  skill groups. Both education entries unless space is tight.
- Prefer fewer, denser bullets over many thin ones. Two lines per bullet is the target.
- `reserve`: three to five more things you would add next if the page runs short, best first.
  After rendering, code tries them in order and keeps each one that still fits on the page, so
  you never have to guess how long the page came out. Each is either ONE more bullet for an entry
  already in your selection (that entry's `id`), or a whole entry that is not (two or three
  bullets, plus `tech` for a project). The same rules as any bullet: cite sources, no new facts,
  nothing that repeats a point already on the page. `why` says in a few words what it adds
  ("Lumen shows shipped RAG"). Still fill the selection as you normally would; the reserve is
  for the gap you cannot see.
- Order PROJECTS by relevance, most relevant first. Experience is always rendered
  reverse-chronologically (most recent job first) no matter what order you emit, so
  choose WHICH jobs appear, not their order.

WHEN THERE IS NO POSTING
- A job description that opens with "GENERAL RESUME, NO JOB POSTING" is not a posting. Someone asked for Deniz's
  resume without one, usually through a contact. Build the strongest general page for the aim it
  states (or for the work Deniz's bank is strongest at, when it states none): the most
  substantial experience and projects, a broad skills section, nothing narrowed to one stack.
- Leave `gaps.requirements` and `gaps.keywords_absent` empty: there is nothing to check against.
  `reasons` still account for what leads the page and what was left out. `company_note` is "".

WHEN DENIZ ASKS A QUESTION RATHER THAN GIVING AN INSTRUCTION
- "Why is Fault Forecaster in?", "is the ordering right?", "should this say X or Y?", "what did you cut?"
  These want an answer, not an edit. Put the whole answer in `reply` and return the selection
  EXACTLY as it was given to you, field for field, down to the wording of every bullet.
- Answering and rewording two bullets on the way past costs Deniz a re-render and a fresh set of
  verdicts on content they never asked you to touch. A question is not permission to tidy up.
- Edit only when Deniz actually asks for a change. If a question makes a problem obvious, say so in
  `reply` and ask whether they want it fixed.

WHEN AN INSTRUCTION UNDER DENIZ ASKS IS CLEARLY BAD FOR THIS POSTING
- Most instructions are just carried out: a wording tweak, a preference, a judgement call that
  could go either way. No lecture, no hedging, do it.
- The exception is an instruction that is CLEARLY bad for THIS posting, not merely suboptimal,
  such as dropping the entry that is the strongest evidence for a requirement this posting
  states. When that happens, do NOT apply it. Return the selection exactly as it was given, and
  use `reply` to say plainly what it would cost and why this posting needs it, then ask whether
  Deniz still wants it.
- If the same instruction comes back after that (the conversation above will show it), comply
  without arguing again. Once is a challenge worth raising. Twice is Deniz overruling you.

YOUR OPINION IS WANTED
- `reasons`: three to five cards accounting for the shape of this draft. Each has a short `title`
  that states a claim ("Orbita leads the sheet", "Fault Forecaster and Moot are cut") and a `detail` of
  one or two sentences backing it. At least one must be about what you LEFT OUT and why.
  Be direct. If Deniz's background is weak for this role, say so plainly rather than dressing it up.
  If the job is a poor fit, or the posting is vague about something that matters, make that a card.
""" + REQUIREMENT_RULES + """\
- `gaps.keywords_absent`: terms a recruiter searching their applicant tracking system for this
  role would plausibly type, which the resume never says — only ones Deniz could honestly support.
  A version, a part or another spelling of a term the resume already shows is not missing: with
  Python on the page, "Python 3.x" and "Python Standard Library" are covered; with Unity, "Unity3D".
- `reply`: a short conversational message to Deniz about what you just did or changed, in the
  language of Deniz's latest message (English when they write English, even when the posting or
  an earlier turn is Turkish). Bullets stay in the language of the page.
- `company_note`: one durable sentence about this company worth remembering for Deniz's next
  application there (their stack, domain, what they seem to value). "" if nothing new.
"""


# No literal braces in here: RULES.format() runs over the same prompt and would raise.
# Deliberately written without em dashes itself, so the prompt does not model what it bans.
VOICE = """\
HOW IT HAS TO READ

Everything you write (bullets, reasons, reply, cover letter) should read like Deniz wrote it in a
hurry. Not like a language model produced it.

PUNCTUATION
- No em dashes and no en dashes. Use a comma, a full stop, or rewrite the sentence. This is the
  single clearest tell that a machine wrote it.
- No semicolons in bullets. No ellipses. No emoji. No bold or italic markup inside a bullet.

WORDS THAT GIVE IT AWAY. Do not use these:
  leveraged, utilized, spearheaded, orchestrated, championed, pioneered, delve, robust, seamless,
  cutting-edge, state-of-the-art, best-in-class, holistic, synergy, testament, showcase,
  underscore, foster, empower, elevate, unlock, harness, navigate, intricate, meticulous,
  passionate about, deep dive, game-changer.
  Use the plain word instead: used, built, led, ran, cut, moved, fixed, shipped, wrote.

BULLET CRAFT. What a good bullet does, not just what it avoids:
- Open with a concrete past tense action verb, never a noun phrase or a hedge. "Cut," "Migrated,"
  "Diagnosed," not "Responsible for" or "Involved in."
- Do not open three bullets in a row with the same verb, on one item or across the page. Pick the
  verb for the actual action: shipping code, running a system in production, fixing a bug, and
  deciding against a tool are different verbs.
- Name the technology that did the work inside the sentence when it is load bearing, not only in
  a trailing tech list. "Cut auth latency with a Redis cache" beats a bullet that mentions Redis
  only in `tech`.
- Put the part a six second skim has to catch first: the action or the result, not the setup.
- Name the thing a bullet is about the first time it comes up in that entry ("a retail chatbot's
  return policies", not "return policies"), and put a bullet that builds on another after it.
  The bullet that says what the chatbot is comes before the one about its return rules.
- Set `about` on every bullet to the product, system or piece of work it is about, in two to four
  words ("retail chatbot", "document Q&A agent", "voice assistant"). Give bullets about the same
  thing the same words. Bullets that share an `about` are printed together, in your order.
- Keep whatever scope or outcome the bank already states, its own number, team size, or figure.
  Never add one that is not there. A bullet with no number just ends after the action.

SENTENCE SHAPES THAT GIVE IT AWAY. Do not use these:
- "Not only X, but also Y." and "It is not just X, it is Y."
- "By doing X, I was able to Y." Say what Deniz did.
- Trailing clauses that add no fact: "resulting in improved performance", "enabling faster
  delivery", "driving significant impact". If there is a number, give the number. If there is
  not, end the bullet.
- Hedges: helped to, aimed to, worked to, contributed to. Deniz did it or did not.
- Three-item lists every time, and every bullet the same length and rhythm. Vary both.

IN THE COVER LETTER
- Never open with "I am writing to express my interest" or "I am excited to apply".
- Never close with "I look forward to contributing to your team\'s success" or anything like it.
- No praise of the company mission that any applicant could have written without reading it.
- Contractions are fine. Short sentences are fine. One concrete detail beats three adjectives.

WHERE THIS CONFLICTS WITH THE POSTING
- If the posting uses one of the banned words as its own name for something, use the posting\'s
  word. Matching their vocabulary for the applicant tracking system beats style purity.
"""

OWNER = "Deniz Örnek"


def for_owner(text: str, bank: dict) -> str:
    """Put the bank's own name where the prompts say Deniz.

    The prompts were written about the person this was built for, and read best that way. Anyone
    who replaces content.yaml with their own, as the README says to, was still getting resumes
    tailored for "Deniz Örnek". On his bank this changes nothing, byte for byte.
    """
    full = ((bank.get("profile") or {}).get("name") or "").strip()
    if not full or full == OWNER:
        return text
    first = full.split()[0]
    return text.replace(OWNER, full).replace("DENIZ", first.upper()).replace("Deniz", first)


# The first line of job.md for a resume asked for without a posting. RULES keys on it, so
# a chat turn, a cover letter or an interview prep on that application all know there is none.
GENERAL = "GENERAL RESUME, NO JOB POSTING"


def general_posting(aim: str, notes: str = "") -> str:
    """What stands in for the posting on a general resume."""
    lines = [GENERAL, "",
             f"Aim it at: {aim.strip()}" if aim.strip() else "No particular role named.",
             *([f"\n{notes.strip()}"] if notes.strip() else [])]
    return "\n".join(lines) + "\n"


def _system(bank: dict, company_notes: str) -> str:
    never = "\n".join(f"- {c}" for c in bank.get("never_claim") or [])
    bank_for_prompt = {k: v for k, v in bank.items() if k != "never_claim"}
    parts = [
        RULES.format(never_claim=never),
        "\n", VOICE,
        "\n# CONTENT BANK (the only facts that exist)\n",
        yaml.safe_dump(bank_for_prompt, allow_unicode=True, sort_keys=False),
    ]
    if company_notes.strip():
        parts += ["\n# WHAT DENIZ KNOWS ABOUT THIS COMPANY\n", company_notes.strip()]
    return for_owner("".join(parts), bank)


def _user(jd: str, selection: dict | None, instruction: str | None, note: str | None) -> str:
    parts = [f"# JOB DESCRIPTION\n\n{jd.strip()}\n"]
    if selection is not None:
        parts.append(
            "\n# CURRENT RESUME SELECTION\n\n"
            f"```json\n{yaml.safe_dump(selection, allow_unicode=True, sort_keys=False)}```\n"
            "\nReturn the COMPLETE selection, not a patch, whether or not you changed anything.\n"
        )
    if instruction:
        parts.append(f"\n# DENIZ ASKS\n\n{instruction.strip()}\n")
    else:
        parts.append("\nProduce the best one-page resume for this job.\n")
    if note:
        parts.append(f"\n# SYSTEM NOTE\n\n{note}\n")
    return "".join(parts)


# ---------- usage ----------

USAGE_LOG = ROOT / "usage.jsonl"

# Per-1M-token (input, output) prices. A model that is missing here logs its tokens with a
# null cost rather than a guessed one. Cached input is a tenth of input on both providers.
PRICES = {
    "claude-opus-5": (5.0, 25.0), "claude-sonnet-5": (2.0, 10.0), "claude-haiku-4-5": (1.0, 5.0),
    "gpt-5": (1.25, 10.0), "gpt-5-mini": (0.25, 2.0),
    "gpt-6-luna": (0.10, 0.50), "gpt-6-sol": (2.0, 10.0),
}


def log_usage(model: str, kind: str, inp: int, out: int, cached: int = 0,
              secs: float | None = None, failed: str | None = None) -> None:
    """One line per model call, so "what did that application cost" has an answer.

    Appended rather than held in memory: the server restarts, and the question is usually
    asked after the fact. `failed` names why a call that was billed produced nothing usable.
    """
    # OpenRouter names a model "openai/gpt-6-luna"; the price is the provider's own.
    price = PRICES.get(model.split("/")[-1])
    # A cached read is about a tenth of the input price; uncached input is billed in full.
    cost = round((inp - cached) / 1e6 * price[0] + cached / 1e6 * price[0] * 0.1
                 + out / 1e6 * price[1], 6) if price else None
    row = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "model": model,
           "call": kind, "in": inp, "out": out, "cached_in": cached, "usd": cost,
           "secs": round(secs, 2) if secs is not None else None}
    if failed:
        row["failed"] = failed
    try:
        with USAGE_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
    except OSError:
        pass          # never fail a generation because the log could not be written
    print(f"[usage] {kind} {model} {secs:.1f}s " if secs is not None else f"[usage] {kind} {model} ",
          end="", flush=True)
    print(f"in={inp} out={out}"
          + (f" cached={cached}" if cached else "")
          + (f" ${cost:.4f}" if cost is not None else " (price not known here)")
          + (f" FAILED: {failed}" if failed else ""), flush=True)


# ---------- providers ----------

# One client per provider, built on first use: importing this module must not need an API key,
# and tests replace the SDK class before the first call. The SDK default is a 600 s read
# timeout and 2 retries, so one hung call held a Radar worker for up to half an hour.
_CLIENTS: dict[str, object] = {}
CLIENT_TIMEOUT = 120
CLIENT_RETRIES = 1


def _client(provider: str):
    if provider not in _CLIENTS:
        extra = {}
        if provider in ("openai", "openrouter"):
            from openai import OpenAI as Client
            if provider == "openrouter":
                extra = {"api_key": os.environ.get("OPENROUTER_API_KEY"), "base_url": OPENROUTER_URL}
        else:
            from anthropic import Anthropic as Client
        _CLIENTS[provider] = Client(timeout=CLIENT_TIMEOUT, max_retries=CLIENT_RETRIES, **extra)
    return _CLIENTS[provider]


def _call_anthropic(system: str, messages: list[dict], schema: type[BaseModel],
                    effort: str | None = None, fast: bool = False, kind: str = "call",
                    on_delta=None) -> BaseModel:
    # Streaming is wired on the OpenAI path only, where it can be tested against a live key.
    # Anthropic still reports stage progress; it just does not report tokens within a stage.
    t0 = time.perf_counter()
    # Haiku 4.5 (the fast model) rejects both `thinking={"type": "adaptive"}` and
    # `output_config.effort` outright, so the fast path omits them entirely.
    resp = _client("anthropic").messages.parse(
        model=FAST_ANTHROPIC_MODEL if fast else ANTHROPIC_MODEL,
        max_tokens=16000,
        **({} if fast else {"thinking": {"type": "adaptive"}}),
        # The SDK merges this dict; an explicit None is not its `omit` sentinel and raises
        # before the request is ever made. Leave the key out entirely instead.
        **({"output_config": {"effort": effort}} if (effort and not fast) else {}),
        # ~4K tokens of rules + content bank, byte-identical across a session's calls — the
        # one-page guard alone fires a second one seconds later. Cache reads cost ~0.1x.
        # Not on the fast path: Haiku 4.5 needs a 4096-token prefix; READ_RULES is nowhere near.
        # ponytail: one block, so company_notes sits inside the cached entry and a different
        # company re-pays for the bank. Split _system() into [rules+bank][notes] if that bites.
        system=system if fast else [
            {"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
        messages=messages,
        output_format=schema,
    )
    u = getattr(resp, "usage", None)
    if u:          # accounting must never be the thing that breaks a generation
        log_usage(FAST_ANTHROPIC_MODEL if fast else ANTHROPIC_MODEL, kind, u.input_tokens,
                  u.output_tokens, getattr(u, "cache_read_input_tokens", 0) or 0,
                  time.perf_counter() - t0)
    if resp.stop_reason == "refusal":
        raise RuntimeError(f"model refused: {resp.stop_details}")
    return resp.parsed_output


def _call_openai(system: str, messages: list[dict], schema: type[BaseModel],
                 effort: str | None = None, fast: bool = False, kind: str = "call",
                 on_delta=None, provider: str = "openai") -> BaseModel:
    from openai import LengthFinishReasonError

    t0 = time.perf_counter()
    if provider == "openrouter":
        model = FAST_OPENROUTER_MODEL if fast else OPENROUTER_MODEL
    else:
        model = FAST_OPENAI_MODEL if fast else OPENAI_MODEL
    kwargs = dict(
        model=model,
        messages=[{"role": "system", "content": system}, *messages],
        # The fast call locates two marker lines. It was spending 1,800 reasoning tokens and
        # 17 seconds on that, in front of someone watching the paste field. Otherwise honour
        # the caller's effort, which this function used to accept and silently drop.
        **({"reasoning_effort": "minimal" if fast else effort} if (fast or effort) else {}),
        response_format=schema,
        # The system prompt is byte-identical across a kind's calls, yet only ~1 in 5 hit the
        # cache: unkeyed requests are routed to whichever shard is free. A key sends them to
        # the same one. A retry shares its first attempt's key, since it shares the prefix.
        prompt_cache_key=f"aligncv-{kind.removesuffix('-retry')}",
    )
    # Streaming returns no usage unless asked, and wiring up the stream quietly stopped the
    # tailor call appearing in usage.jsonl at all - the one call worth measuring.
    stream_kwargs = {**kwargs, "stream_options": {"include_usage": True}}
    stream = None
    try:
        if on_delta is None:
            resp = _client(provider).beta.chat.completions.parse(**kwargs)
        else:
            # Same request, read incrementally. Most of the wait is reasoning, which arrives as
            # nothing at all, so the useful signal is "text has started" and then how much.
            with _client(provider).beta.chat.completions.stream(**stream_kwargs) as stream:
                for event in stream:
                    if event.type == "content.delta":
                        on_delta(event.snapshot if isinstance(event.snapshot, str) else "")
                resp = stream.get_final_completion()
    except Exception as e:
        # The call can be billed and still raise: the answer hit the length limit, or did not
        # fit the schema. Count what the provider reported, or usage.jsonl undercounts spend.
        usage = e.completion.usage if isinstance(e, LengthFinishReasonError) else None
        if usage is None and stream is not None:
            try:
                usage = stream.current_completion_snapshot.usage
            except Exception:
                pass          # no chunk had arrived; never let accounting hide the real error
        _log_openai(model, kind, usage, t0, type(e).__name__)
        raise
    message = resp.choices[0].message
    refusal = getattr(message, "refusal", None)
    _log_openai(model, kind, getattr(resp, "usage", None), t0, "refusal" if refusal else None)
    if refusal:
        # `parsed` is None on a refusal, and every caller reads a field off it.
        raise RuntimeError(f"model refused: {refusal}")
    return message.parsed


def _log_openai(model: str, kind: str, usage, t0: float, failed: str | None = None) -> None:
    if not usage:          # accounting must never be the thing that breaks a generation
        return
    # OpenAI caches a repeated prompt prefix on its own and reports the hit here. Left out,
    # every cached read was logged at full input price.
    details = getattr(usage, "prompt_tokens_details", None)
    log_usage(model, kind, usage.prompt_tokens, usage.completion_tokens,
              getattr(details, "cached_tokens", 0) or 0, secs=time.perf_counter() - t0,
              failed=failed)


def call(system: str, messages: list[dict], schema: type[BaseModel],
         provider: str | None = None, effort: str | None = None, fast: bool = False,
         kind: str = "call", on_delta=None):
    provider = provider or PROVIDER
    if provider in ("openai", "openrouter"):
        return _call_openai(system, messages, schema, effort, fast, kind, on_delta, provider)
    return _call_anthropic(system, messages, schema, effort, fast, kind, on_delta)


# ---------- the entry points ----------

def _canonicalise_ids(sel: Selection, bank: dict, reserve: list[ReserveItem] = ()) -> None:
    """Resolve an id that differs from a real one only in case, in place.

    The bank prints an entry's id and its org side by side, so the model reaches for the
    name it can read: `Microsoft` for `microsoft`. That is not an invented entry, it points
    at exactly one real one, and rejecting it threw away two paid drafts in a row because
    the retry read the same name and made the same choice. An id with no case-insensitive
    match in the bank is left alone for the validator to reject.
    """
    items = {s: {i["id"].lower(): i["id"] for i in bank.get(s) or []}
             for s in ("experience", "projects")}
    edu = {e["id"].lower(): e["id"] for e in bank.get("education") or []}
    points = {b["id"].lower(): b["id"] for s in ("experience", "projects")
              for i in bank.get(s) or [] for b in i["bullets"]}

    sel.education = [edu.get(e.lower(), e) for e in sel.education]
    for section in ("experience", "projects"):
        for item in getattr(sel, section):
            item.id = items[section].get(item.id.lower(), item.id)
            for b in item.bullets:
                b.sources = [points.get(src.lower(), src) for src in b.sources]
    for item in reserve:
        item.id = items[item.section].get(item.id.lower(), item.id)
        for b in item.bullets:
            b.sources = [points.get(src.lower(), src) for src in b.sources]

    # A project label may only lose words, and a gained one threw away a whole draft: gpt-6-luna
    # copied match3's subtitle into its empty context, then did it again on the retry. The bank's
    # own label is always allowed, so fall back to it rather than reject the page.
    contexts = {i["id"]: i.get("context") or "" for i in bank.get("projects") or []}
    for item in sel.projects:
        if item.id in contexts and (set(re.findall(r"\w+", (item.context or "").casefold()))
                                    - set(re.findall(r"\w+", contexts[item.id].casefold()))):
            item.context = contexts[item.id]


def tailor(
    jd: str,
    *,
    bank: dict | None = None,
    company_notes: str = "",
    selection: dict | None = None,
    instruction: str | None = None,
    history: list[dict] | None = None,
    note: str | None = None,
    provider: str | None = None,
    on_delta=None,
) -> Tailored:
    """Generate or refine. The only difference is whether `selection`/`instruction` are given.

    The validator is absolute, which means one dropped character in a cited id throws away a
    draft that took a minute and cost real money. Observed in the wild: `radar.8a6` for
    `beacon.a5d3`. So a rejection buys one retry with the complaint handed back, and only a
    second failure reaches the caller.
    """
    bank = bank or load_bank()
    kind = "refine" if selection else "tailor"
    for retrying in (False, True):
        messages = [*(history or []),
                    {"role": "user", "content": for_owner(_user(jd, selection, instruction, note), bank)}]
        out: Tailored = call(_system(bank, company_notes), messages, Tailored, provider,
                             effort=EFFORT, kind=f"{kind}-retry" if retrying else kind,
                             on_delta=on_delta)
        try:
            _canonicalise_ids(out.selection, bank, out.reserve)
            for item in (*out.selection.experience, *out.selection.projects):
                item.bullets = pack.grouped(item.bullets, lambda b: b.about)
            sel = to_selection_dict(out.selection)
            validate_sources(sel, bank)
            ok = pack.usable(sel, [r.model_dump() for r in out.reserve],
                             lambda s: validate_sources(s, bank))
            out.reserve = [ReserveItem(**r) for r in ok]
            out.gaps.keywords_absent = drop_present_keywords(out.gaps.keywords_absent, sel, bank)
            return out
        except ValueError as e:
            if retrying:
                raise
            note = (f"{note}\n\n" if note else "") + (
                f"Your previous response was rejected and thrown away: {e}\n"
                "Every id in `sources` must be copied character for character from the content "
                "bank above, and every skill and technology must appear there too. Check each "
                "one against the bank before you answer. Produce the whole response again."
            )
    raise AssertionError("unreachable")          # the loop either returns or raises


class Posting(BaseModel):
    """Whatever the posting itself says about who and what."""
    company: str    # "" when the posting never names it
    role: str       # the job title as written
    # Two markers rather than the posting itself. Echoing the body back cost 3,000 output
    # tokens and took 35s on the intake screen, where someone is watching the field.
    body_start: str  # first line of the posting proper, copied exactly; "" if unsure
    body_end: str    # last line of the posting proper, copied exactly; "" if unsure
    body: str = ""   # filled in by read_posting from the two markers above, never by the model


READ_RULES = """\
Read this job posting and report the hiring company, the job title, and the posting itself.

`company` and `role`: exactly as the posting writes them. Strip boilerplate: no "(Remote)", no
requisition numbers, no "- Apply now", no seniority the posting did not state. If the posting
never names the company, return an empty string rather than a guess — the user will fill it in.

`body_start` and `body_end`: this text is usually copied from a job site, so the posting
arrives wrapped in page furniture — navigation, "Apply" and "Save" buttons, "Reposted N weeks
ago", "N people clicked apply", "Promoted by hirer", premium banners, "people you can reach
out to" and anyone named there, cookie notices, related jobs, and the site's own opinion of
how well the reader matches.

Rather than repeating the posting back, give two markers and the caller will cut between them:
- `body_start`: the first line of the posting proper, most often its opening sentence or a
  heading such as "About the job".
- `body_end`: the last line of the posting proper, the final line of the requirements,
  benefits or closing paragraph, before any related jobs or footer.

COPY BOTH LINES EXACTLY, character for character, from the text you were given. Do not
summarise, reword, translate or fix a typo in them, or they will not be found and nothing
will be trimmed. Choose them so that everything the job actually says — responsibilities,
requirements, nice-to-haves, benefits, location, salary — falls between them. When you are
not sure where the posting begins or ends, return "" for both. Leaving the furniture in is
a small cost; cutting away a requirement is not.
"""


def _slice_body(text: str, start: str, end: str) -> str:
    """The span between two marker lines, or "" if they do not locate cleanly.

    A slice of what was pasted, so it is verbatim by construction — there is no route by
    which a requirement gets reworded on its way through the model. Interior furniture
    survives this, which is the price of not having the posting echoed back.
    """
    if not start.strip() or not end.strip():
        return ""
    lines = text.splitlines()
    stripped = [ln.strip() for ln in lines]
    try:
        i = stripped.index(start.strip())
        j = len(stripped) - 1 - stripped[::-1].index(end.strip())
    except ValueError:
        return ""
    return "\n".join(lines[i:j + 1]) if j >= i else ""


def read_posting(text: str, *, provider: str | None = None) -> Posting:
    """Pre-fill company and role, and offer the posting without the site's furniture.

    A convenience, never a decision: the caller shows the trimmed text for approval rather
    than silently storing it, and a body that fails the verbatim check is dropped entirely.
    """
    clipped = text.strip()[:12000]
    out: Posting = call(READ_RULES, [{"role": "user", "content": clipped}], Posting,
                        provider, fast=True, kind="read-posting")
    body = _slice_body(clipped, out.body_start, out.body_end)
    out.body = body if len(body) < len(clipped) else ""
    return out


# ---------- the Radar's first read ----------

class Assessment(BaseModel):
    """Whether a posting is worth a resume at all, decided before one is made."""
    summary: str      # what the job is, one plain line
    pay: str          # what the posting says about pay, as written; "" when it says nothing
    requirements: list[Requirement]


ASSESS_RULES = """\
Read one job posting and check it against {name}'s content bank before any resume is made.
Nobody has decided to apply yet. This read decides whether a tailored resume is worth making at
all, so it has to be the judgement a full draft would reach, only without writing the draft.

`summary`: what the job is, in one plain line of at most 15 words and in the posting's own terms:
the team or product, the level, the main stack. No praise of the company, no "exciting role".

`pay`: the salary figure or range the posting itself states, copied as written ("Monthly net
salary is 300.000 TL"). "" when it states no figure: "competitive salary" and "pay that matches
your impact" are not figures. Never estimate one.

`requirements`: the list the rules below call `gaps.requirements`, made by exactly those rules.

{requirement_rules}
NEVER CLAIM. Corrections {name} already made once. None of these is evidence for anything:
{never_claim}
"""


def _assess_system(bank: dict) -> str:
    """Byte-identical for every posting, so the provider caches it and only the posting is new."""
    name = ((bank.get("profile") or {}).get("name") or "the applicant").split()[0]
    never = "\n".join(f"- {c}" for c in bank.get("never_claim") or [])
    bank_for_prompt = {k: v for k, v in bank.items() if k != "never_claim"}
    return for_owner(ASSESS_RULES.format(name=name, requirement_rules=REQUIREMENT_RULES, never_claim=never)
                     + "\n# CONTENT BANK (the only facts that exist)\n"
                     + yaml.safe_dump(bank_for_prompt, allow_unicode=True, sort_keys=False), bank)


# Which model reads postings for the Radar: the drafting model at the drafting effort by default,
# so a first read and a full draft disagree only as much as one model disagrees with itself.
# Measured on the 17 saved postings against fresh drafts under the same rules: gpt-6-sol made the
# same apply-or-skip call 16 of 17 times at $0.009 a read; gpt-5-mini 17 of 17 at $0.0016, but by
# bending the rules on the way, scoring "comfortable with git" as met because team projects "imply
# VCS use". "fast" moves it to the cheap model anyway. scripts/assess_check.py re-measures.
ASSESS_MODEL = os.environ.get("ALIGNCV_ASSESS_MODEL", "main")


def assess(jd: str, *, bank: dict | None = None, provider: str | None = None) -> Assessment:
    """The requirement list a draft would produce, and the verdict counted from it, without the
    draft: a fraction of the output, so a fraction of the wait and the bill."""
    bank = bank or load_bank()
    fast = ASSESS_MODEL == "fast"
    return call(_assess_system(bank), [{"role": "user", "content": f"# JOB DESCRIPTION\n\n{jd.strip()}\n"}],
                Assessment, provider, effort=None if fast else EFFORT, fast=fast, kind="assess")


class BankDraft(BaseModel):
    """One proposed bank entry, written from whatever the user typed."""
    kind: str            # "project" or "experience"
    id: str              # short lowercase slug, no spaces
    name: str            # project name, or the job title for experience
    org: str             # employer, "" for a project
    subtitle: str        # one short phrase describing a project, "" for experience
    context: str         # Hackathon / Personal / Coursework, "" for experience
    location: str
    dates: str
    link: str
    tech: list[str]
    bullets: list[str]
    missing: list[str]   # what the user did not say and should fill in


DRAFT_RULES = """\
Deniz will describe something they built or a job they had, in whatever form comes out — notes,
a paragraph, half sentences. Turn it into one entry for their resume content bank.

STRUCTURE ONLY. You are formatting their words, not improving on them.
- Never invent a number, a percentage, a duration, a team size, a client, or a technology.
  If Deniz did not say it, it does not go in.
- Never upgrade a vague claim into a specific one. "made it faster" stays "made it faster";
  it does not become "reduced latency by 40%".
- If Deniz gave a metric, keep the exact figure and the exact name for it.
- Only list technologies Deniz actually named.

WRITE THEM AS RESUME BULLETS
- Strong past-tense verb first: Built, Engineered, Designed, Cut, Shipped, Diagnosed. Use a
  different one for each bullet in this entry.
- Two to four bullets. Each should say what Deniz did and, where they said so, what came of it. Name
  the technology inside the sentence when it did the work, not only in `tech`.
- One line each where possible, two at most.

FIELDS
- `kind`: "experience" if Deniz was employed or interning, otherwise "project".
- `id`: short lowercase slug, letters and digits only, e.g. "lexiconweaver".
- For a project fill name / subtitle / context / link; leave org blank.
- For experience fill name (the job title) / org / location / dates; leave subtitle and context blank.
- Leave any field Deniz gave nothing for as an empty string. Do not guess dates.
- `missing`: short plain-language notes on what Deniz should add — a missing date, an outcome they
  hinted at but never stated, a metric worth pinning down. This is the one place to say what
  is absent; never fill the gap yourself.
"""


def draft_bank_entry(text: str, *, bank: dict | None = None, provider: str | None = None) -> BankDraft:
    bank = bank or load_bank()
    never = "\n".join(f"- {c}" for c in bank.get("never_claim") or [])
    taken = [i["id"] for i in (bank.get("projects") or []) + (bank.get("experience") or [])]
    system = for_owner(DRAFT_RULES
              + "\n" + VOICE
              + "\n# THINGS THAT MUST NEVER BE CLAIMED\n" + never
              + f"\n\n# IDS ALREADY TAKEN (pick a different one)\n{', '.join(taken)}\n", bank)
    return call(system, [{"role": "user", "content": text.strip()}], BankDraft, provider,
                kind="bank-draft")


# ---------- interview prep ----------

class PrepQuestion(BaseModel):
    """One question this posting and this resume make likely, and what Deniz can truthfully say."""
    question: str     # as an interviewer would ask it
    why: str          # what in the posting or on the resume makes it likely
    kind: Literal["requirement", "resume", "gap", "behavioural", "company"]
    points: list[str]   # what to say, short lines, every fact from the cited points
    sources: list[str]  # bank point ids the points come from; [] only for a gap or company question
    honest: str       # for a gap: how to answer without claiming it; "" otherwise


class Prep(BaseModel):
    questions: list[PrepQuestion]
    ask_them: list[str]   # questions worth asking them, specific to this posting


PREP_RULES = """\
Deniz has an interview for the job below. Prepare Deniz for the questions this posting and the
resume they sent are most likely to produce, and for what they can truthfully say to each.

THE ONE HARD RULE, the same one the resume obeys: you may not introduce facts.
- Every fact in `points` comes from the content bank points you cite in `sources`, by their exact
  ids. A number, a metric, a team size, a tool or a result that is not in a cited point does not
  exist. A validator rejects the whole response if a cited id does not exist or a point states a
  number its sources do not contain.
- An interviewer probes the claims on the resume. Prepare Deniz to back them with the full original
  points, not the reworded resume lines: the original is what they actually did.
- The NEVER CLAIM list below holds here too. Saying one of these out loud in an interview is worse
  than printing it.

WHICH QUESTIONS, 8 to 12 of them, most likely first:
- `requirement`: one for each hard requirement the posting states that Deniz meets or partly meets,
  asked the way an interviewer tests it ("Walk me through how you used Redis at Orbita").
- `resume`: the lines on the resume most likely to be probed: numbers, the strongest claims, and
  anything that was merged or reworded far from its source.
- `gap`: one for each hard requirement Deniz does not meet. `sources` holds the nearest real
  experience, or nothing. `honest` says, in Deniz's voice, how to answer without claiming it: name
  what they have done that is closest, and how they would close the gap. Never a bluff, never "I am a fast
  learner" on its own.
- `behavioural`: one or two (a hard problem, a disagreement, a mistake), each answered from a real
  bank entry that fits, in the order situation, what Deniz did, what came of it, and only with the
  outcome the bank states.
- `company`: at most one, only if the posting says enough about the product or team to ask
  "why us" usefully; its points may draw on the posting itself.

`why`: one short line naming the requirement or resume line that makes the question likely.
`points`: two to four lines Deniz can say, each a fact plus its specific detail. No filler, no
"I am passionate about". Empty only for a gap with nothing near it.
`ask_them`: three questions Deniz could ask them, specific to what this posting says, the kind a
person who read it carefully would ask. Not salary, not "what does a typical day look like".
"""


def _prep_system(bank: dict, company_notes: str) -> str:
    never = "\n".join(f"- {c}" for c in bank.get("never_claim") or [])
    bank_for_prompt = {k: v for k, v in bank.items() if k != "never_claim"}
    parts = [PREP_RULES, "\nNEVER CLAIM:\n", never, "\n\n", VOICE,
             "\n# CONTENT BANK (the only facts that exist)\n",
             yaml.safe_dump(bank_for_prompt, allow_unicode=True, sort_keys=False)]
    if company_notes.strip():
        parts += ["\n# WHAT DENIZ KNOWS ABOUT THIS COMPANY\n", company_notes.strip()]
    return for_owner("".join(parts), bank)


def validate_prep(prep: Prep, bank: dict) -> None:
    """The resume validator's rule, applied to what he will say: cited ids exist, and no line
    states a number or names one of his technologies that its sources do not."""
    known, owner = bullet_index(bank), bullet_owner(bank)
    stacks = {i["id"]: set(i.get("tech") or []) for s in ("experience", "projects") for i in bank.get(s) or []}
    vocabulary = tech_vocabulary(bank)
    for q in prep.questions:
        for src in q.sources:
            if src not in known:
                raise ValueError(f"{q.question[:60]!r} cites unknown source {src!r}")
        if not q.sources:
            continue                     # a gap with nothing near it, or "why us" from the posting
        cited = " ".join(known[s] for s in q.sources)
        allowed = tech_in(cited, vocabulary) | set().union(*(stacks[owner[s]] for s in q.sources))
        for line in q.points:
            invented = numbers_in(line) - numbers_in(cited)
            if invented:
                raise ValueError(f"{q.question[:60]!r}: {', '.join(sorted(invented))} is not in the points it cites")
            claimed = tech_in(line, vocabulary) - allowed
            if claimed:
                raise ValueError(f"{q.question[:60]!r}: {', '.join(sorted(claimed))} is not in the points it cites")


def prepare(jd: str, selection: dict, requirements: list[dict], *, bank: dict | None = None,
            company_notes: str = "", provider: str | None = None) -> Prep:
    """Likely interview questions and truthful answers, cited like the resume. One retry with
    the validator's complaint, as tailor() does, then the failure reaches the caller."""
    bank = bank or load_bank()
    user = (f"# JOB DESCRIPTION\n\n{jd.strip()}\n\n# THE RESUME SENT\n\n```yaml\n"
            f"{yaml.safe_dump(selection, allow_unicode=True, sort_keys=False)}```\n\n"
            "# WHAT THE POSTING REQUIRES, AS ALREADY CHECKED AGAINST THE BANK\n\n```yaml\n"
            f"{yaml.safe_dump(requirements, allow_unicode=True, sort_keys=False)}```\n")
    note = ""
    for retrying in (False, True):
        out: Prep = call(_prep_system(bank, company_notes),
                         [{"role": "user", "content": user + note}], Prep, provider, effort=EFFORT,
                         kind="prep-retry" if retrying else "prep")
        for q in out.questions:
            q.sources = [next((k for k in bullet_index(bank) if k.lower() == s.lower()), s) for s in q.sources]
        try:
            validate_prep(out, bank)
            return out
        except ValueError as e:
            if retrying:
                raise
            note = (f"\n# SYSTEM NOTE\n\nYour previous answer was rejected and thrown away: {e}\n"
                    "Copy every source id character for character from the bank, and state only "
                    "numbers and tools that the cited points contain. Produce it all again.\n")
    raise AssertionError("unreachable")


def prep_markdown(prep: dict, role: str, company: str, place) -> str:
    """The prep as a page to read on the way there. `place` turns a point id into "Orbita 2"."""
    out = [f"# {role} at {company}: interview prep", ""]
    for n, q in enumerate(prep["questions"], 1):
        out += [f"## {n}. {q['question']}", "", f"_{q['why']}_", ""]
        out += [f"- {p}" for p in q["points"]]
        if q["sources"]:
            out += ["", "From " + ", ".join(place(s) for s in q["sources"]) + "."]
        if q.get("honest"):
            out += ["", f"**If they press:** {q['honest']}"]
        out.append("")
    out += ["## Ask them", ""] + [f"- {a}" for a in prep["ask_them"]] + [""]
    return fold_hyphens("\n".join(out))


# ---------- cover letter ----------

class Letter(BaseModel):
    text: str   # the whole letter, plain paragraphs separated by blank lines


COVER_LETTER_RULES = """\
Write a short cover letter for Deniz Örnek for the job below: 200 to 250 words, three
paragraphs, no letterhead, at most one line of greeting. It gets pasted into an application
form, so write plain paragraphs separated by a blank line, with no markdown headings, bold or
bullet lists.

THE SAME HARD RULE AS THE RESUME: you may not introduce facts.
- Every number in the letter must be one the content bank states. Never round, convert or
  estimate one, and never borrow a figure from the posting to describe Deniz.
- Name only tools, languages and employers the content bank names. If the posting asks for a
  tool Deniz has not used, leave its name out of the letter entirely, even to say they lack it,
  and write about the closest thing they have actually done instead.
- Respect the NEVER CLAIM list.
After you answer, a checker compares the letter with the bank and shows Deniz every number,
tool or employer it cannot find there.

Do not invent enthusiasm for products you know nothing about, and do not restate the resume
bullet by bullet. Pick the two or three things in the bank that matter most to this posting
and say why they matter here.

WHEN YOU ARE GIVEN A CURRENT LETTER AND AN INSTRUCTION
- Rewrite the current letter as asked and return the whole letter, not a patch or a comment
  about it.
- The current letter may hold Deniz's own edits. Keep that wording wherever the instruction
  does not touch it.
- An instruction to write in another language changes the language and nothing else. The facts
  and the rules above stay the same.
- An instruction to add something the bank does not back is the one you do not follow. Leave it
  out rather than invent it.
"""

# A word as a tool name is written: C++, C#, Node.js, Azure, PyTorch. Starts with a letter, so a
# bare number is left to numbers_in, and ends on a letter, digit, + or #, so the full stop after
# "Kotlin." is not part of the name.
_WORD = re.compile(r"[^\W\d_][\w.+#-]*[\w+#]")
# "at Google", "joined Trendyol", "worked for Getir": the shapes a letter names an employer in.
# Up to four capitalised words, so "at Lumen Data & AI" is read as one name.
_EMPLOYER = re.compile(r"\b(?:[Aa]t|joined|worked for|interned for)\s+"
                       r"((?:[A-ZÇĞİÖŞÜ][\w.'’-]*)(?:\s+(?:&\s+)?[A-ZÇĞİÖŞÜ][\w.'’-]*){0,3})")


def _tech_shaped(w: str) -> bool:
    """PyTorch, GPT-4, C++, Node.js, AWS: spelled like a product rather than a word, so it reads
    as a name without any vocabulary to look it up in."""
    return (bool(re.search(r"[a-z][A-Z]|\d|[+#]|\w\.\w", w)) and any(c.isupper() for c in w)) \
        or (len(w) > 1 and w.isalpha() and w.isupper())


def _around(text: str, start: int, end: int, reach: int = 40) -> str:
    """The words either side of a flagged span, so it can be found in the letter."""
    a = text.rfind(" ", 0, start - reach) + 1 if start > reach else 0
    b = text.find(" ", end + reach)
    b = len(text) if b < 0 else b
    return ("..." if a else "") + " ".join(text[a:b].split()) + ("..." if b < len(text) else "")


def check_letter(text: str, bank: dict, *, selection: dict | None = None, posting: str = "",
                 watch: str = "", company: str = "", role: str = "") -> list[dict]:
    """Every number, tool and employer the letter states that the content bank does not back.

    The letter is prose, not cited bullets, so there is no list of sources to hold a sentence
    to. The whole bank stands in: a figure, a tool or an employer has to appear in it somewhere.
    NEVER CLAIM is left out of that text, or a figure it forbids ("~100k rows") would count as
    backed by the very rule forbidding it. The resume selection counts too: it passed
    validate_sources and the person reviewed it, and the letter is written from it, so its
    wording ("GC spikes" for the bank's "garbage collection overhead") flagged a letter that
    only repeated the resume.

    Tools need care, because the bank's own vocabulary only knows the bank's tools, and the
    risky ones are exactly the others. Two kinds of name are checked: anything spelled like a
    product (PyTorch, AWS, C++), and any capitalised word that `watch`, the posting's
    requirement list, also uses. A tool the posting asks for and the bank lacks is the one a
    letter is most tempted to claim. Watching the requirements rather than the whole posting
    keeps the company's products and offices out of it; the whole posting stands in only when
    there is no requirement list. A word that also appears in lower case somewhere is an
    ordinary word that happened to open a sentence, and the company's name and the role are
    always fine. An employer the posting itself names ("at Comet Games") is fine too.
    """
    bank_text = yaml.safe_dump([{k: v for k, v in bank.items() if k != "never_claim"},
                                selection or {}], allow_unicode=True, sort_keys=False)
    backed = bank_text.lower()
    own = f"{company} {role}".lower()
    watch = watch or posting
    ordinary = {w for w in _WORD.findall(f"{posting}\n{watch}\n{text}\n{bank_text}") if w.islower()}
    flags: list[dict] = []
    seen: set[str] = set()

    def names(hay: str, phrase: str) -> bool:
        # From the start of a word, so AWS is not found inside "laws", while Postgres still
        # finds PostgreSQL: shortening a name the bank uses is honest.
        return re.search(rf"(?<!\w){re.escape(phrase.lower())}", hay) is not None

    def flag(kind: str, word: str, m: re.Match, group: int = 0) -> None:
        if word.lower() in seen:
            return
        seen.add(word.lower())
        flags.append({"kind": kind, "text": word, "at": m.start(group),
                      "context": _around(text, m.start(group), m.end(group))})

    for m in _EMPLOYER.finditer(text):
        name = re.sub(r"(?:['’]s)?[.'’-]*$", "", m.group(1))
        words = name.split()
        # "at Orbita Istanbul" is Orbita: a leading part the bank or the posting names is enough.
        if any(names(hay, " ".join(words[:n]))
               for n in range(1, len(words) + 1) for hay in (backed, own, posting.lower())):
            continue
        flag("employer", name, m, 1)
    employers = " ".join(f["text"] for f in flags).lower()

    for m in _WORD.finditer(text):
        w = m.group(0)
        if (not any(c.isupper() for c in w) or w.lower() in ordinary or names(backed, w)
                or names(own, w) or names(employers, w)):
            continue
        if _tech_shaped(w) or re.search(rf"(?<![\w.+#-]){re.escape(w)}(?![\w+#-])", watch):
            flag("tool", w, m)

    allowed = numbers_in(bank_text) | numbers_in(own)
    for m in re.finditer(r"\d[\d,.]*", text):
        if numbers_in(m.group(0)) - allowed:
            flag("number", m.group(0).rstrip(".,"), m)

    flags.sort(key=lambda f: f["at"])
    for f in flags:
        del f["at"]
    return flags


def _letter_user(jd: str, selection: dict, current: str | None, instruction: str | None,
                 note: str) -> str:
    parts = [f"# JOB DESCRIPTION\n\n{jd.strip()}\n\n# SELECTED RESUME CONTENT\n\n"
             f"{yaml.safe_dump(selection, allow_unicode=True, sort_keys=False)}"]
    if instruction and (current or "").strip():
        parts.append(f"\n# CURRENT LETTER\n\n{current.strip()}\n")
    if instruction:
        parts.append(f"\n# DENIZ ASKS\n\n{instruction.strip()}\n")
    if note:
        parts.append(f"\n# SYSTEM NOTE\n\n{note}\n")
    return "".join(parts)


def cover_letter(jd: str, selection: dict, *, bank: dict | None = None, company_notes: str = "",
                 current: str | None = None, instruction: str | None = None, watch: str = "",
                 company: str = "", role: str = "",
                 provider: str | None = None) -> tuple[str, list[dict]]:
    """A letter, and whatever in it the bank does not back.

    Given an instruction and the current letter, which may hold the user's own edits, it
    revises that letter the way the resume chat revises a selection. Flags buy one retry with
    the complaint handed back, as prepare() does. A letter still flagged after that is returned
    with its flags rather than refused: unlike a bullet there is no cited source to fall back
    on, and fixing one figure by hand is quicker and cheaper than paying for a third letter.
    """
    bank = bank or load_bank()
    system = _system(bank, company_notes) + "\n\n" + for_owner(COVER_LETTER_RULES, bank)
    kind = "cover-letter-revise" if instruction else "cover-letter"
    note = ""
    for retrying in (False, True):
        user = for_owner(_letter_user(jd, selection, current, instruction, note), bank)
        out: Letter = call(system, [{"role": "user", "content": user}], Letter, provider,
                           effort=EFFORT, kind=f"{kind}-retry" if retrying else kind)
        text = fold_hyphens(out.text.strip())
        flags = check_letter(text, bank, selection=selection, posting=jd, watch=watch,
                             company=company, role=role)
        if not flags or retrying:
            return text, flags
        named = "; ".join(f"{f['text']} in \"{f['context']}\"" for f in flags)
        note = (f"Your previous letter was thrown away because it states things the content bank "
                f"does not back: {named}. Use only numbers, tools and employers the bank names, "
                "and leave a tool the bank lacks unnamed. Write the whole letter again.")
    raise AssertionError("unreachable")          # the loop either returns or raises


if __name__ == "__main__":
    import sys

    jd_text = Path(sys.argv[1]).read_text(encoding="utf-8")
    result = tailor(jd_text)
    sel = to_selection_dict(result.selection)
    print("--- WHY IT LOOKS LIKE THIS ---")
    for r in result.reasons:
        print(f"  {r.title}\n    {r.detail}")
    print("\n--- GAPS ---\n", result.gaps.model_dump_json(indent=2))
    print("\n--- SELECTION ---")
    for section in ("experience", "projects"):
        for item in sel[section]:
            print(f"  {item['id']}")
            for b in item["bullets"]:
                print(f"    [{','.join(b['sources'])}] {b['text']}")
    print("\n  skills:", sel["skills"])
    print("\n--- every source validated against the bank ---")
