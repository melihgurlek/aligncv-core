"""The two things that silently break everything: escaping and source validation."""
import pytest

from aligncv.render import (escape_tex, fold_hyphens, full_selection, load_bank,
                            render_tex, tech_in, tech_vocabulary, validate_sources)

BANK = load_bank()


def test_escapes_latex_specials():
    assert escape_tex("R&D 90% $5 a_b #1 {x} ~ ^") == (
        r"R\&D 90\% \$5 a\_b \#1 \{x\} \textasciitilde{} \textasciicircum{}"
    )
    # backslash first, so its replacement is not itself escaped
    assert escape_tex("a\\b") == r"a\textbackslash{}b"


def test_a_skill_group_name_with_an_ampersand_does_not_kill_the_compile():
    """The group name is free text the model writes, and it lands inside \\textbf{...}.
    "ML & AI" used to reach LaTeX bare, which reads it as an alignment tab and dies with
    "Misplaced alignment tab character &" — a whole paid-for draft lost to one character.
    """
    sel = full_selection(BANK)
    sel["skills"] = {"ML & AI": ["Python"], "50% $ Tools": ["Git"]}
    tex = render_tex(sel, BANK)
    assert r"\textbf{ML \& AI:}" in tex and r"\textbf{50\% \$ Tools:}" in tex


def test_full_bank_renders():
    tex = render_tex(full_selection(BANK), BANK)
    assert "\\begin{document}" in tex and "\\end{document}" in tex
    assert "Deniz Örnek" in tex


def test_rejects_invented_bullet():
    sel = {"education": [], "experience": [], "skills": {},
           "projects": [{"id": "beacon", "bullets": [
               {"text": "Scaled the system to 40 million users.", "sources": ["beacon.99"]}]}]}
    with pytest.raises(ValueError, match="unknown source"):
        validate_sources(sel, BANK)


def test_rejects_bullet_stolen_from_another_item():
    from aligncv.render import bullet_index
    fords = [i for i in bullet_index(BANK) if i.startswith("fleet.")]
    sel = {"education": [], "experience": [], "skills": {},
           "projects": [{"id": "beacon", "bullets": [
               {"text": "borrowed", "sources": [fords[0]]}]}]}
    with pytest.raises(ValueError, match="does not belong"):
        validate_sources(sel, BANK)


def test_rejects_invented_skill():
    sel = {"education": [], "experience": [], "projects": [],
           "skills": {"Systems": ["Kubernetes"]}}
    with pytest.raises(ValueError, match="not in the bank"):
        validate_sources(sel, BANK)


def test_rejects_tech_not_on_that_project():
    sel = {"education": [], "experience": [], "skills": {},
           "projects": [{"id": "beacon", "tech": ["Kubernetes"], "bullets": [
               {"text": "ok", "sources": [BANK["projects"][0]["bullets"][0]["id"]]}]}]}
    with pytest.raises(ValueError, match="not listed on project"):
        validate_sources(sel, BANK)


def test_pdf_text_is_ats_parsable(tmp_path):
    """Every fact a parser needs must survive extraction.

    Carlito's default oldstyle figures render digits that extract as nothing at all —
    phone number, employment dates and every metric silently vanish. Lining figures fix
    it; this test is here so the fix cannot be undone by a font change.
    """
    from pypdf import PdfReader

    from aligncv.render import compile_pdf

    pdf, _ = compile_pdf(render_tex(full_selection(BANK), BANK), tmp_path)
    text = " ".join(p.extract_text() for p in PdfReader(str(pdf)).pages)
    squashed = " ".join(text.split())

    for needed in ["Deniz", "Örnek", "deniz@example.com", "555", "2021", "2026",
                   "92.8", "18.6", "p95", "Recall@5"]:
        assert needed in squashed, f"{needed!r} did not survive PDF text extraction"


def test_experience_is_always_reverse_chronological():
    """A backend role might make an old internship most relevant, but resumes don't reorder jobs."""
    sel = full_selection(BANK)
    sel["experience"].reverse()            # oldest first, as a model or hand edit might produce
    tex = render_tex(sel, BANK)
    positions = [tex.index(escape_tex(i["dates"])) for i in BANK["experience"]]
    assert positions == sorted(positions), "experience must render newest-first"


def test_project_heading_is_one_line_with_the_name_first():
    """Deniz's layout puts name, subtitle and context on a single bold line, no right column."""
    from aligncv.render import project_heading

    radar = next(p for p in BANK["projects"] if p["id"] == "beacon")
    # a hyphen joins the name to its subtitle; an en dash separates the context
    assert project_heading(radar) == \
        "BEACON - Alert Routing & Incident Timeline – Hackathon"

    # homework and side projects go unlabelled: "– Coursework" read like a second-year student
    assert project_heading({"name": "NYC Bike", "subtitle": "Trips", "context": "Coursework"}) == "NYC Bike - Trips"
    assert project_heading({"name": "AlignCV", "subtitle": "", "context": "Personal"}) == "AlignCV"

    tex = render_tex(full_selection(BANK), BANK)
    assert "\\resumeProject{BEACON - Alert Routing \\& Incident Timeline \u2013 Hackathon}" in tex
    assert r"\resumeHeading{AI Engineer}{Lumen Data \& AI}{Jun 2026 - Nov 2026}" in tex


def test_quotes_open_and_close_correctly():
    """A bare " is a closing quote in TeX; both ends came out as ” in the rendered PDF."""
    assert escape_tex('a "Scout" engine') == "a ``Scout'' engine"
    assert escape_tex('an unmatched " quote') == "an unmatched '' quote"
    assert "``Compare with Current Policy''" in render_tex(full_selection(BANK), BANK)


def test_point_ids_are_stable_under_reordering():
    """The whole reason ids exist: moving a point must not change what a citation means."""
    from aligncv.render import bullet_index
    import copy

    before = bullet_index(BANK)
    shuffled = copy.deepcopy(BANK)
    shuffled["experience"][0]["bullets"].reverse()
    after = bullet_index(shuffled)
    assert before == after, "a reorder changed what at least one citation resolves to"


def test_numbers_must_come_from_the_cited_points():
    """Drift inside a sentence is the realistic failure, and prose rules do not stop it."""
    from aligncv.render import bullet_index, numbers_in

    assert numbers_in("1,000-task queue at 90%+") == {"1000", "90"}
    assert numbers_in("18.60% and 18.6%") == {"18.6"}

    orbita = next(i for i in BANK["experience"] if i["id"] == "orbita")
    queue = next(b for b in orbita["bullets"] if "1,000-task" in b["text"])

    ok_sel = {"education": [], "projects": [], "skills": {},
              "experience": [{"id": "orbita", "bullets": [
                  {"text": "Built a 1,000-task queue.", "sources": [queue["id"]]}]}]}
    validate_sources(ok_sel, BANK)                       # the figure is in the source

    drifted = {"education": [], "projects": [], "skills": {},
               "experience": [{"id": "orbita", "bullets": [
                   {"text": "Processed 1,000 transactions per second at 40% less cost.",
                    "sources": [queue["id"]]}]}]}
    with pytest.raises(ValueError, match="not in the points this cites"):
        validate_sources(drifted, BANK)

    assert "1000" in bullet_index(BANK)[queue["id"]].replace(",", "")


def test_the_whole_bank_survives_number_containment():
    """Every bank point must be able to cite itself, or the rule is unusable."""
    validate_sources(full_selection(BANK), BANK)


def test_unicode_dashes_become_ascii_hyphens():
    """A model writes "non\u2011blocking" with U+2011; an ATS searching "non-blocking" must match."""
    assert escape_tex("non\u2011blocking") == "non-blocking"
    # The cover letter is markdown a human pastes into a form, so it folds too.
    assert fold_hyphens("non\u2011blocking") == "non-blocking"
    assert escape_tex("a\u2010b") == "a-b"
    # En and em dashes carry meaning here, so they survive: project_heading separates
    # a project's context with an en dash.
    assert escape_tex("a\u2013b a\u2014b") == "a\u2013b a\u2014b"


def test_every_project_title_is_the_same_size(tmp_path):
    """A LaTeX size switch is not scoped by \\item, so an unbraced \\small on the first
    project's tech line shrank the title of every project after it. The first one looked
    right, which is why it reached a downloaded PDF before anyone noticed."""
    from pypdf import PdfReader

    from aligncv.render import compile_pdf

    pdf, _ = compile_pdf(render_tex(full_selection(BANK), BANK), tmp_path)
    bold = []

    def visit(text, cm, tm, font_dict, font_size):
        if text.strip() and "Bold" in str((font_dict or {}).get("/BaseFont", "")):
            bold.append((round(font_size, 1), text.strip()))

    for page in PdfReader(str(pdf)).pages:      # the whole bank runs past one page
        page.extract_text(visitor_text=visit)

    titles = {name: size for size, name in bold if " - " in name}
    assert len(titles) > 1, f"expected several project titles, saw {titles}"
    assert len(set(titles.values())) == 1, f"project titles differ in size: {titles}"

    # and they match the headings above them, rather than all being uniformly wrong
    headings = {size for size, name in bold if name.endswith(",")}
    assert set(titles.values()) == headings, f"projects {set(titles.values())} vs headings {headings}"


# The type scale this design uses, as (size, weight). The point of pinning it is that a
# style change must be an explicit edit here, not something that reaches a downloaded PDF.
TYPE_SCALE = {(24.8, "reg"),                  # the name
              (12.0, "reg"),                  # section headings
              (10.9, "reg"), (10.9, "bold"),  # entry headings and project titles
              (10.0, "reg"), (10.0, "bold")}  # bullets, skill labels, tech lines


def _runs(tmp_path):
    """Every text run in a rendered PDF as (size, weight, text), plus LaTeX's complaints."""
    from pypdf import PdfReader

    from aligncv.render import compile_pdf

    warnings: list[str] = []
    pdf, _ = compile_pdf(render_tex(full_selection(BANK), BANK), tmp_path, warnings=warnings)
    out = []

    def visit(text, cm, tm, font_dict, font_size):
        if text.strip():
            bold = "Bold" in str((font_dict or {}).get("/BaseFont", ""))
            out.append((round(font_size, 1), "bold" if bold else "reg", text.strip()))

    for page in PdfReader(str(pdf)).pages:      # the whole bank runs past one page
        page.extract_text(visitor_text=visit)
    return out, warnings


def test_the_document_holds_to_one_type_scale(tmp_path):
    """Every format test here was written after a defect reached a PDF. This one is meant to
    catch the next one instead: it asserts on style properties that hold whatever the bank
    says, so editing content cannot break it but changing how things look will."""
    runs, warnings = _runs(tmp_path)

    used = {(size, weight) for size, weight, _ in runs}
    assert used == TYPE_SCALE, f"type scale drifted: {used ^ TYPE_SCALE}"

    sections = {t: s for s, _, t in runs if t in {"Education", "Skills", "Experience", "Projects"}}
    assert len(sections) == 4 and len(set(sections.values())) == 1, sections

    # Markers get their own check because a drift in them sits inside the scale above and
    # would pass it. This found a real defect on its first run: the first bullet of every
    # list was rendering a size larger than the rest.
    markers = {s for s, _, t in runs if t == "\u2022"}
    assert len(markers) == 1, f"bullet markers render at more than one size: {markers}"

    assert not warnings, "text runs past the margin:\n" + "\n".join(warnings)


def test_a_reworded_bullet_cannot_pick_up_a_technology():
    """Rewording to match the posting is the point; smuggling a tool in while doing it is the
    risk. Checked rather than instructed, like the numbers rule beside it."""
    orbita = next(i for i in BANK["experience"] if i["id"] == "orbita")
    redis = next(b for b in orbita["bullets"] if "Redis" in b["text"])

    def sel(text):
        return {"education": [], "projects": [], "skills": {},
                "experience": [{"id": "orbita", "bullets": [{"text": text, "sources": [redis["id"]]}]}]}

    # rewording freely around what the source actually says is fine
    validate_sources(sel("Cut read latency on hot paths by putting Redis in front of them."), BANK)

    # a technology belonging to a DIFFERENT entry is not: BullMQ is BEACON's, not this job's
    with pytest.raises(ValueError, match="not in the points this cites"):
        validate_sources(sel("Cut read latency with Redis, queued through BullMQ."), BANK)

    # but this job's own declared stack is fair game wherever it appears in this job. Docker
    # is in orbita's `tech` and in another of its points, so saying it here claims nothing
    # the bank does not already say, and rejecting it cost a real draft.
    validate_sources(sel("Cut read latency with Redis, containerised with Docker."), BANK)

    # What this does NOT catch: a technology the bank never mentions anywhere. The vocabulary
    # is built from the bank, so "Kubernetes" is not in it to be recognised. Only the prompt
    # rules stand against that, which is weaker than arithmetic.
    validate_sources(sel("Cut read latency with Redis on Kubernetes."), BANK)


def test_the_technology_check_does_not_fire_on_ordinary_words():
    """A false rejection throws away a paid-for draft, so the vocabulary has to be careful."""
    vocab = tech_vocabulary(BANK)
    assert "Go" not in vocab and "C" not in vocab      # too short to match safely

    # substrings of longer words must not count as a claim
    assert tech_in("Dockerfile-free deployment", vocab) == set()
    assert tech_in("reactive design", vocab) == set()
    # but the real name, as written, does
    assert "Docker" in tech_in("containerised with Docker", vocab)


def test_every_bank_point_survives_the_technology_check():
    """The rule is unusable if the bank's own wording trips it."""
    validate_sources(full_selection(BANK), BANK)


def test_bottom_gap_is_large_on_a_thin_page_and_small_on_a_full_one(tmp_path):
    """Calibrates the fill-the-page guard in app.py: a selection with just one experience
    entry and one project leaves a big empty band pypdf can measure, while a selection with
    several entries fills the page and leaves little."""
    from aligncv.render import bottom_gap_fraction, compile_pdf

    def picks(items, n, bullets):
        return [{"id": i["id"], **({"tech": (i.get("tech") or [])[:4]} if "tech" in i else {}),
                 "bullets": [{"text": b["text"], "sources": [b["id"]]} for b in i["bullets"][:bullets]]}
                for i in items[:n]]

    thin = {"education": [BANK["education"][0]["id"]],
            "experience": picks(BANK["experience"], 1, 2),
            "projects": picks(BANK["projects"], 1, 2), "skills": {}}
    full = {"education": [e["id"] for e in BANK["education"]],
            "experience": picks(BANK["experience"], 2, 3),
            "projects": picks(BANK["projects"], 2, 3), "skills": BANK["skills"]}

    thin_pdf, thin_pages = compile_pdf(render_tex(thin, BANK), tmp_path / "thin")
    full_pdf, full_pages = compile_pdf(render_tex(full, BANK), tmp_path / "full")
    assert thin_pages == 1 and full_pages == 1, "both fixtures must land on one page to be comparable"

    thin_gap = bottom_gap_fraction(thin_pdf)
    full_gap = bottom_gap_fraction(full_pdf)
    assert thin_gap > 0.4, thin_gap
    assert full_gap < 0.15, full_gap
    assert thin_gap - full_gap > 0.25, (thin_gap, full_gap)


def test_a_bullet_may_name_a_technology_the_entry_itself_declares():
    """"orbita: Docker is not in the points this cites", on a job whose bank entry lists
    Docker in its stack and says "containerized with Docker" in another point.

    The stack belongs to the whole job, so naming it in any of that job's bullets claims
    nothing the bank does not already say. A technology from somewhere else still does.
    """
    bank = load_bank()
    job = next(i for i in bank["experience"] if i["id"] == "orbita")
    assert "Docker" in job["tech"], "fixture assumes the bank declares Docker on this job"
    plain = next(b for b in job["bullets"] if "Docker" not in b["text"])

    def selection(text):
        return {"education": [], "experience": [{"id": "orbita",
                                                 "bullets": [{"text": text, "sources": [plain["id"]]}]}],
                "projects": [], "skills": {}}

    validate_sources(selection("Shipped the Go service in Docker."), bank)

    # and the door stays shut on a technology this job never declared
    with pytest.raises(ValueError, match="Qdrant"):
        validate_sources(selection("Shipped the Go service on Qdrant."), bank)


def test_a_bullet_may_use_a_number_from_the_entry_name():
    """"match3: 3 is not in the points this cites", on a bullet calling the project a
    match-3 engine. The name is the bank's own label for it, not a new claim.
    """
    bank = load_bank()
    point = next(i for i in bank["projects"] if i["id"] == "match3")["bullets"][0]

    def selection(text):
        return {"education": [], "experience": [],
                "projects": [{"id": "match3", "bullets": [{"text": text, "sources": [point["id"]]}]}],
                "skills": {}}

    validate_sources(selection("Built the grid for a match-3 engine in Unity."), bank)

    # a number from nowhere is still rejected
    with pytest.raises(ValueError, match="40"):
        validate_sources(selection("Cut match-3 frame time by 40%."), bank)


def test_a_resume_may_trim_a_project_label_but_never_add_to_it():
    """"Remove the capstone label" was refused: the page could only print the bank's context."""
    from aligncv.render import project_heading
    bank = load_bank()
    sel = full_selection(bank)
    p = sel["projects"][0]
    bank_p = next(x for x in bank["projects"] if x["id"] == p["id"])
    words = (bank_p.get("context") or "").split()
    p["context"] = " ".join(words[:-1])
    validate_sources(sel, bank)
    p["context"] = ""
    validate_sources(sel, bank)
    assert project_heading(bank_p, "") == project_heading({**bank_p, "context": ""})
    p["context"] = "Capstone Winner"
    with pytest.raises(ValueError, match="context"):
        validate_sources(sel, bank)
