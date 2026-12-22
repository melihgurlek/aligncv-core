# Backlog

Ideas from the Stitch "Provenance Studio" concept that are not in the build, and why. Each entry
says what would have to become true first — none of them are "someday maybe", they are blocked on
something specific.

---

## Blocked on: we would have to invent the number

The Stitch mock leans on confidence metrics throughout. They are the best ideas in it visually and
the most dangerous to ship, because **this product's entire claim is that it does not fabricate.**
A tool that invents "88% aligned" has broken its own promise on the first screen.

> **Built, 2026-09-11.** Requirements are now extracted per posting with `hard` and `met` flags,
> and `fit_verdict()` counts them in code — "Good fit · 5 of 6", never a percentage. When a hard
> requirement is unmet it says so plainly: *"Your time is probably better spent elsewhere unless
> you know someone there."* The section below is kept for the reasoning that got there.

### Match score on the intake screen
> *"88% Aligned", "Fit Inspector", "Standby Mode"*

Shown while the job description is still being pasted, before any model has run. There is nothing
to compute it from.

**To make it real:** score after generation, from something defensible — the fraction of stated
requirements in `gaps.covered` over `covered + missing`, shown as "4 of 6 requirements covered"
rather than a percentage. A percentage implies a precision the method does not have. Cheap to add
once we trust the requirement extraction, which needs checking against real postings first.

### Determinism and grounding meters
> *"90% Deterministic", "Semantic Grounding in progress… 58% Completed", "Transparent Synthesis Reasoning"*

There is no determinism measurement and no grounding pipeline with stages. The real process is one
API call.

**To make it real:** nothing here is recoverable as a number. The honest version already shipped —
reason cards that state decisions in words. If progress during the 10–30s call is wanted, stream
the model's own output and show what it is actually doing.

### "18 verified claims" / "100% of claims backed by verified facts"
Every claim is backed by construction — the validator rejects the response otherwise. So the
number is always 100%, which makes it decoration rather than information.

**To make it real:** report it only when it is ever false, e.g. after a hand edit that breaks a
citation. A badge that can only say one thing is not a badge.

### One-page budget in lines
> *"Exact 1-Page Budget (51 lines)"*

We know the page count, not the line count.

**To make it real:** genuinely feasible — extract text line positions from the compiled PDF with
`pypdf` and count. Would let the editor warn *"three lines from spilling"* before it spills, which
is more useful than reacting after. Worth doing; just not yet measured.

---

## Blocked on: the feature does not exist

### Workspaces and sync
> *"Syncs automatically across your workspaces", a sidebar of target workspaces*

There is one folder on one laptop. No account, no server, no second device.

**To make it real:** this is the multi-user question. Everything needed is already file-shaped, so
the migration is `applications/` → rows and `content.yaml` → a table. Deliberately deferred until
there is a second user, per the original plan.

### Per-point inclusion toggles in the content view
> *"Click checkmark to toggle active inclusion in this target resume", "3 of 3 bullets selected"*

Editing the open resume from inside the bank modal. Genuinely good — it collapses two screens into
one. Not built because point identity is positional (`orbita.0`), so toggling from the bank means
reconciling two representations of the same selection.

**To make it real:** give bank points stable ids instead of array positions. That also fixes the
deletion guard in `PUT /api/bank`, which currently refuses removals rather than renumbering. One
change, two problems solved — the strongest candidate on this list.

### Category filter tabs in the content view
> *"All (6) · Experience (2) · Projects (2) · Skills (1) · Education (1)"*

Worth having once the bank outgrows one screen. At 16 entries scrolling is fine.

---

## Rejected outright

- **Custom zoom and "Fit Width" controls on the PDF** — the browser's viewer already does this.
- **Material-3 token soup** (`surface-container-lowest`, `on-tertiary-fixed-variant`, …) — over a
  hundred tokens for a palette that needs a dozen.
- **Inter for the resume points in the rail** — the rail sets them in Carlito, the typeface the PDF
  actually uses, so the margin reads as the document rather than as a form. Worth keeping.
