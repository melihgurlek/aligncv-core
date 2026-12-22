# AlignCV — screen inventory

A design brief. Every screen, state, control and string in the app as it exists today, written
so someone who has never seen the code can redesign it.

---

## 1. What the product is

A local, single-user desktop web app for **tailoring one resume per job application**.

The user pastes a job description. The app picks which of their jobs, projects and skills belong
on a one-page resume for that job, renders it as a PDF, explains every choice, and lists what the
job asks for that the user cannot honestly claim. They then refine it by editing points directly
or by asking in plain language.

**Who uses it:** someone who applies to a lot of jobs and rewrites their resume every time —
a software engineer, an economics graduate, anyone with more experience than fits on one page.
Comfortable with software; not looking for a developer tool.

**Runs on:** one person's laptop, 1920×1080. Single user, no accounts, no
login, no sharing. One browser tab, kept open across a session of applying.

### The idea the whole design hangs on

Every point on the resume is **traceable**. The user keeps a *content bank* — the full set of
things they have actually done. The AI may reorder, cut, merge and reword what is in the bank; it
may never add anything that is not. Each point on a rendered resume records which bank points it
came from, and the interface shows when wording has drifted from the original.

There is also a **never-claim list**: corrections the user has already made once (a project
feature they did not actually build, a metric that must keep its real name, a figure under NDA).
These are shown to the AI on every request.

A design that makes provenance feel like bookkeeping has missed the point. It is the reassurance
the product sells: *nothing on this page is something you cannot defend in an interview.*

---

## 2. Shell

One viewport, no page scroll. Four regions plus a persistent ask bar.

```
┌────────────┬──────────────────────────────────┬────────────────────┐
│            │ Backend Engineer example co [2 to review][Draft ▾]    │
│  SIDEBAR   │      [Download PDF] [Write cover letter] [Rebuild PDF]│
│            ├──────────────────────────────────┬────────────────────┤
│  companies │                                  │ Review Edit Fit    │
│  and their │         THE RESUME PDF           │ Posting Company    │
│    jobs    │         (the hero, white)        │                    │
│            │                                  │   editor / panels  │
│            │                                  │                    │
│ ─────────  │                                  │                    │
│ [New appl] │                                  │                    │
│ [Your cont]│                                  │                    │
├────────────┴──────────────────────────────────┴────────────────────┤
│  (conversation, expandable)                                        │
│  [ Ask for a change — try "swap BEACON for Moot"    ] [Send] [C] │
└────────────────────────────────────────────────────────────────────┘
```

Current proportions: icon rail 72px, navigation 280px, rail 400px, top bar 56px, document fills
the rest. At 1440px and above the navigation is pinned open in its own column. Below that it
becomes an overlay drawer opened from the rail, and below 900px the shell stacks to one column
with a mode bar.

### 2.1 Sidebar

A list of **companies**, each expanding to the applications made at that company. Filing by
company is deliberate: the second application at a company should benefit from the first.

- Company row: disclosure caret, company name, count of applications.
- Application row: status dot, role title. The open one is highlighted.
- Footer, always visible: **New application** (primary), **Your content** (secondary), and the
  **provider select** — *Claude* or *GPT*. Provider is global rather than per application, so it
  sits with navigation rather than in the top bar, and persists across restarts.
- Above it: the content-bank summary, which answers "what will this draw on" without scoring it.

Status is one of `draft · applied · interviewing · offer · rejected`, each with its own colour.
Status colours are a closed set and must not be reused for anything else.

Empty: *"Nothing here yet. Start with a job description."*

### 2.2 Top bar

Role title, company name, then right-aligned:

- **Readiness badge** — *"N things to review"*, or *"Ready to send"* in the verified colour when
  nothing is outstanding. Clicking it opens the Review tab. This replaced the separate page badge
  and fit button: both were states to notice, and neither said what to do about it.
- **Status select** — the five statuses above.
- **Download PDF** — the only filled button in the bar. Everything else is outlined, because on a
  finished application this is the one thing you came to do.
- **Write cover letter** — opens the cover letter modal (slow, 10–30s).
- **Rebuild PDF** — recompiles without calling the AI (fast, 1–3s).

Below 900px the top bar hides its secondary controls and the navigation drawer carries copies of
them instead. Above that width the drawer hides those copies, so nothing appears twice.

Before anything is open the document area becomes the intake screen: one dominant job-description
field, compact company and role that fill themselves in, a secondary posting URL, and a panel
answering *what will AlignCV use* — counts of jobs, projects, schools and skill groups, plus the
never-claim count. The ask bar stays visible but disabled; there is nothing yet to change.

### 2.3 Document

The rendered PDF in an iframe, max 880px wide, on a recessed ground. It is the only pure-white
surface in the app, so it reads as the real object. It reloads after every change.

### 2.4 Ask bar

Always visible at the bottom. A text input, a **Send** button, and a **Conversation** toggle that
expands the message history above it (up to 42% of the viewport).

Placeholder: *"Ask for a change — try "swap BEACON for Moot" or "shorten the Orbita bullets""*
While working: *"Thinking — this takes a moment…"*

Above the input sits a **row of reason cards** — the AI's account of the current draft, one card
per decision, each a short claim plus a sentence backing it. At least one is always about what it
*cut*. Example: *"Fault Forecaster, LexiconWeaver and Moot are cut — strong work, wrong job. Nothing in
them speaks to backend infrastructure."*

Below that, **suggestion chips** carry real example instructions (*Swap BEACON for Moot*,
*Shorten the Orbita points*). Clicking one sends it. They exist so the interaction teaches itself
without anyone reading a hint.

---

## 3. Screen: first run / new application

Shown in the document area when nothing is open. Also reachable any time via **New application**.

Two columns: the form, and a panel headed **What it draws on** listing real counts from the bank
(jobs, projects, schools, skill groups) and the number of never-claim rules. It is deliberately
counts and not a match score — there is nothing to score against before the model has run.

The form:

| Field | Placeholder |
|---|---|
| Company | `Orbita` |
| Role | `Backend Engineer` |
| Link to the posting (optional) | `https://…` |
| Job description (textarea) | `Paste the whole posting here.` |

Heading: **New application**
Body: *"Paste the posting. You get a one-page draft, an explanation of every choice, and a list of
what the job asks for that you cannot back up."*
Button: **Build my resume** → while working, **Reading the posting…**

This call takes 10–30 seconds and then renders a PDF. It is the moment the product proves itself,
and right now it is a plain form with a spinner hairline. **This is the weakest screen and the one
most worth redesigning.**

Validation: all three required fields must be filled — *"Fill in the company, the role and the job
description."*

---

## 4. Screen: application (the main working view)

The rail has five tabs, opening on **Review**.

### 4.0 Review tab — what needs attention

The default surface. It opens with the **fit verdict** — the headline, the met-of-total count and
the advice — because whether to apply at all outranks everything under it, and it used to be a tab
click away where it went unread. Clicking it opens the full requirement list in Fit.

Below that it lists only what can materially change the application, ordered by
consequence: the PDF runs over one page, a claim is not backed by the bank, a hard requirement is
unmet, a point was merged or reworded and is worth checking, then a supportable posting keyword
the resume never says. Informational and resolved items do not compete with active work.

When nothing is outstanding it collapses to a single **Ready to send** confirmation and the
Download PDF button becomes the strongest control in the shell.

### 4.1 Edit tab — the editor

Sections in the order they appear on the paper: **Education → Skills → Experience → Projects**.
Each section header carries an **Add** menu listing bank items not currently on the resume.

Each entry shows its title and subtitle, a remove control, its points, and:

- **Experience** — points only. *Experience always renders newest-first and cannot be reordered;
  that is enforced in code, not offered as a choice.*
- **Projects** — points plus editable technology chips (**Add tech**), drawn only from what that
  project actually used.
- **Skills** — groups of chips, each removable, with **Add** per group and **Add group**.

**Points** are click-to-edit. They are set in the resume's own typeface (Carlito, the metric
clone of Calibri) so the rail reads as the document rather than as a form. Below each point:

Under every point sits a one-line **citation**, the signature element of the interface:

| Case | Line |
|---|---|
| Unchanged | ✓ *Word for word from Orbita 1* (emerald) |
| Reworded | ✎ *Reworded from Orbita 1 · show original* (ochre) |
| Merged | ✎ *Merged and reworded from Orbita 1 and Orbita 3 · show original* |
| Unbacked | ⚠ *Not backed by your content. Saving this will be refused.* (crimson) |

The original text is **collapsed behind "show original"**, set in the resume's own typeface. This
matters: an earlier build printed every original inline and four lines of grey text under each
point buried the resume.

Editing a point saves immediately and re-renders the PDF. If the server rejects the edit, the
error appears and **the edit stays on screen** so it can be corrected rather than lost.

### 4.2 Fit tab

Three lists answering "should I even apply":

- **What you can back up** — the job's requirements the resume evidences.
- **What this job wants that you cannot** — requirements with nothing behind them.
  Empty state: *"Nothing — you cover the stated requirements."*
- **Words in the posting your resume never says** — ATS keywords absent from the document, limited
  to ones the user could honestly support.

### 4.3 Posting tab

The pasted job description as plain text. Read-only.

### 4.4 Company tab

A free-text notes field for this company — what they build, their stack, who the user spoke to,
what came up in a phone screen. *"Anything you write here is given to the AI for every application
at this company."* Saved with a **Save notes** button.

The AI may also append a dated line here on its own after each application, so the file grows as
the user applies more than once at one company.

---

## 5. Screen: Your content (modal, ~980px)

The user's whole content bank, and the place they add to it. Reached from the sidebar.

Header: **Your content** + **Close**.
Sticky bar: *"AlignCV may reorder, cut, merge and reword anything here. It can never add something
that is not."* plus a **Save changes** button (disabled until something is edited).

### 5.1 Free-text capture — the entry point for new material

A panel at the top:

**Just tell it what you did**
*"Notes, half sentences, whatever. It will shape them into resume points and add the entry below
for you to check. It will not invent a number you did not say."*

Textarea, placeholder:
*"Built a CLI in Go that batches our nightly exports. Uses worker pools, cut the run from about an
hour to twenty minutes. Weekend project, on my GitHub."*

Button: **Draft an entry** → **Reading…**

The result is inserted as a new, highlighted card in the right section, **unsaved**, for the user
to check and correct. Where the AI could not fill something in it attaches a note:
**"Worth adding before you rely on this:"** followed by e.g. *"When you built it."* It never
guesses a date or a metric.

This is the flow that keeps the bank current, so it should feel like the easiest thing in the app.

### 5.2 The bank itself

Sections: **Education, Experience, Projects, Skills**, each with an add control
(*Add a school / Add a job / Add a project / Add a group*).

Every entry is a card with editable header fields and editable points:

| Section | Header fields |
|---|---|
| Education | school, degree, dates, location |
| Experience | job title, company, dates, location, technology chips |
| Projects | name, subtitle, context (Hackathon / Personal / Coursework), link, technology chips |

Each card is tagged relative to the application currently open, and the two states differ in kind
rather than in degree — an opacity drop alone read as a rendering glitch, and consecutive unused
entries ran together with no visible boundary:

- **In this resume** — raised white paper, solid edge, soft drop shadow, and a green spine down the
  left. Filled green tag.
- **Not used here** — recessed into the surface: a darker fill, inset shadow, no spine, outlined
  tag. It reads as part of the desk rather than part of the document.

Individual points used on the open resume are marked too, so the user can see which edits will
change the document behind the modal.

### 5.3 Things it must never say

A distinct block at the bottom listing the never-claim rules, editable, with **Add a rule**.
*"Corrections you have already made once. Every prompt carries them, so they cannot creep back in."*

Ten rules exist today. Examples:

- *"LexiconWeaver did NOT integrate quantized Llama 3.1 or any local LLM inference…"*
- *"The Fault Forecaster metric is '92.8% zero-shot Recall@5'. Never restate it as '92.8% accuracy'…"*
- *"Never state the size of the Fault Forecaster Otosan dataset (possibly NDA-protected)."*

This block deserves a treatment that reads as a safeguard the user owns, not as a warning
the software is issuing at them.

### 5.4 Save behaviour

**Save changes** writes the bank to disk. Adding and editing are always safe. **Deleting** a point
can be refused: a point's identity is its position, so removing one would silently re-point saved
applications at the wrong text. The server names the applications still holding it:

> *"Those points are still in use, so they cannot be removed: orbita/2026-09-11-backend-engineer
> still uses orbita.2, orbita.3"*

---

## 5b. Screen: Radar

Opened from the **Radar** button under New application in the rail and the drawer, which carries a
count of postings worth a look that have been read since the Radar was last opened. Like the
intake, it takes the document and the rail together; the ask bar is hidden, since there is nothing
on the page for it to change.

**Top bar:** *Radar*, then *N companies · checked 2 hours ago*, a **Watchlist** button and **Check
now** (primary). A check reports its stages in the status line under the top bar ("Comet Games: 20
open on Lever", "Reading Software Engineer at Peak (3 of 12)"), then a sentence: *12 new postings,
5 read, 7 still to read.*

**Sections**, each with a count and a fold:

- **Worth a look** (open by default): cards, best verdict first, then newest. Each card: the
  verdict headline in its colour, a *New* tag when read since the last visit, the met-of-total
  count; the title; *company · place · posted 3 days ago* (or *open since Mar 2022* for a standing
  role) *· Lever*; the one-line summary; the pay in green where the posting states a figure; the
  advice; then **Tailor a résumé** (primary), **Posting ↗**, **Not for me**, and *What they ask
  for (5)*, which unfolds the same requirement rows as the Fit tab.
- **Not read yet**: through the filters but past the per-check cap. One action reads them all, with
  the measured cost: *Read these 7 · about $0.06*.
- **Probably not** (folded): Weak fit cards.
- **Set aside by your filters** (folded): rows with the reason (*"senior" in the title*, *in
  Berlin*, *remote, but only in United Kingdom*) and **Read anyway**.
- **Tailored**: rows linking to the application made from each.
- **Not for you** (folded): dismissed postings, with **Restore**.

Empty sections other than *Worth a look* are not drawn. With nothing watched the page is a single
card, *Watch the companies you would work for*, with **Add a company**.

### 5b.1 Watchlist (modal)

**Add a company** takes a name or a link. Each board found is listed as *Lever · cometgames · 20
open* with whose board it says it is (or, in ochre, that it does not say) and five of its roles
with their places, then **Watch**. **Watching** lists each board with an editable company name, a
link to the board, its last status (*20 open*, or the error in red) and a remove control.
**Filters**: chip lists for *Roles*, *Rule out* and *Places*, and *Read at most N postings per
check*. Saving follows the bank's rules: nothing is discarded silently.

### 5b.2 Fit check on the intake

Under the link field: **Is it worth it? Check the fit first**. It reads the pasted posting and
shows the verdict card in place (*First read, before any résumé*), with the summary, pay, advice
and a folded requirement list, and the button goes away until the posting is edited. Arriving from
a Radar card, the card is already there (*The Radar read this posting*).

## 6. Screen: cover letter (modal)

Opened from the top bar. Plain text, 200–250 words, three paragraphs, generated from the same job
description and the selected resume content. Currently a preformatted text block with a Close
button — **no copy control, no edit, no regenerate.** Worth improving.

---

## 7. Cross-cutting states

| State | Current treatment |
|---|---|
| **Working (AI)** | A 2px animated hairline under the top bar. Inputs and buttons disable. 10–30s. |
| **Working (render only)** | Same hairline, 1–3s. |
| **Error** | A floating strip above the ask bar, red left border, message and dismiss. Dismissed with Escape. |
| **Nothing open** | Sidebar, top bar and rail each carry their own short line; document shows the new-application form. |
| **Two-page resume** | Page badge turns red: *"2 pages — too long"*. The app auto-retries once on first generation, then reports rather than looping. |

Long AI waits are the dominant interaction cost and are currently represented by one hairline.

---

## 8. Data the screens bind to

```jsonc
// an application
{
  "company": "orbita", "role": "Backend Engineer", "url": "", "status": "draft",
  "created": "2026-09-11T21:16:41+00:00", "pages": 1,
  "selection": {
    "education": ["ait"],
    "experience": [{ "id": "orbita",
      "bullets": [{ "text": "Built a performance-oriented Go backend…",
                    "sources": ["orbita.0", "orbita.2"] }] }],
    "projects":  [{ "id": "beacon", "tech": ["TypeScript", "Redis"],
      "bullets": [{ "text": "…", "sources": ["radar.2"] }] }],
    "skills": { "Languages": ["Go", "Python"] }
  },
  "reasons": [{ "title": "Orbita leads the sheet",
                "detail": "It is the only Go, Redis, Postgres and Docker experience you have." }],
  "gaps": { "covered": [], "missing": [], "keywords_absent": [] },
  "messages": [{ "role": "assistant", "content": "…" }]
}
```

```jsonc
// the content bank
{
  "profile":    { "name": "…", "email": "…", "phone": "…", "location": "…",
                  "github": "…", "linkedin": "…" },
  "education":  [{ "id": "ait", "school": "…", "degree": "…", "dates": "…", "location": "…" }],
  "experience": [{ "id": "orbita", "role": "…", "org": "…", "location": "…", "dates": "…",
                   "tech": ["Go"], "bullets": ["…"] }],
  "projects":   [{ "id": "beacon", "name": "…", "subtitle": "…", "context": "Hackathon",
                   "tech": ["TypeScript"], "link": "", "bullets": ["…"] }],
  "skills":     { "Languages": ["Go"], "ML/AI": ["PyTorch"] },
  "never_claim": ["…"]
}
```

A point's id is `"<entry id>.<index>"` — `orbita.0` is the first point of the Orbita job. A
resume point may cite several, because two bank points are often merged into one denser line.

Scale to design for: 3 jobs, 6–10 projects, 4–5 skill groups, tens of applications across roughly
a dozen companies. Points are one to two lines each.

---

## 9. Constraints on any redesign

- **One self-contained HTML file, no build step.** Tailwind via the play CDN and Google Fonts
  (including Material Symbols) are the only external requests. No npm, no bundler, no component
  library, no framework. Design tokens are CSS custom properties that Tailwind's colours point at,
  so light and dark are one set of classes and two variable blocks.
- **Light and dark** must both be explicitly painted; the user's system setting decides.
- Keyboard focus visible, `prefers-reduced-motion` respected.
- 1920×1080 is the target; it must stay usable down to about 1240px.
- The rendered resume PDF is produced by LaTeX and is **not** designed here — only the app around
  it. It is Calibri-metric, one page, and it is what the employer sees.

## 10. Mistakes already made, and fixed

Kept as a list of things not to repeat:

1. The chat did not read as a chat — now a full-width field with a Send button and example chips.
2. The interface read as a developer tool: monospace identifiers, uppercase letterspaced labels,
   one-word buttons. The user is writing, not debugging.
3. The PDF was squeezed into a narrow column while chat took a fifth of the screen.
4. The user could not see their own content. The bank existed only inside add-menus.
5. A primary button turned white-on-white on hover (a CSS specificity trap: `.btn:hover` set a
   background `.btn.pri:hover` never reset).
6. Every reworded point printed its original inline, burying the page in grey text.
7. Material Symbols ligatures put literal text (`arrow_upward`) into the accessibility tree. Every
   icon is `aria-hidden`; icon-only controls carry an `aria-label`.

See `backlog.md` for what was consciously left out and what would unblock it.

## 11. The one thing to get right

The user's real fear is not an ugly resume. It is sending out a claim they cannot defend — they
have already done it once, in a resume that went out with a feature they never built. Everything
about provenance, the reworded-from line, the never-claim list, the "not backed by anything"
warning, exists to answer that fear.

Make that reassurance feel calm and native rather than like a compliance panel, and the design
is right.
