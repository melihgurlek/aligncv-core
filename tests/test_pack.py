"""Filling from the reserve, with the render faked: what is kept, skipped and refused."""
from aligncv import pack


def b(*sources, text="x"):
    return {"text": text, "sources": list(sources)}


SEL = {"education": [], "experience": [{"id": "job", "bullets": [b("job.1"), b("job.2")]}],
       "projects": [{"id": "p1", "tech": [], "bullets": [b("p1.1"), b("p1.2")]}], "skills": {}}


def test_one_more_bullet_goes_on_the_entry_it_names():
    out = pack.apply_reserve(SEL, {"section": "experience", "id": "job", "bullets": [b("job.3")]})
    assert [x["sources"] for x in out["experience"][0]["bullets"]][-1] == ["job.3"]
    assert len(SEL["experience"][0]["bullets"]) == 2, "the input is not mutated"


def test_a_point_already_on_the_page_reworded_adds_nothing():
    item = {"section": "experience", "id": "job", "bullets": [b("job.1", text="reworded")]}
    assert pack.apply_reserve(SEL, item) is None


def test_a_new_entry_needs_two_bullets():
    one = {"section": "projects", "id": "p2", "tech": ["Go"], "bullets": [b("p2.1")]}
    two = {**one, "bullets": [b("p2.1"), b("p2.2")]}
    assert pack.apply_reserve(SEL, one) is None
    out = pack.apply_reserve(SEL, two)
    assert out["projects"][-1] == {"id": "p2", "tech": ["Go"], "bullets": two["bullets"]}


def _lines(sel):
    return sum(len(e["bullets"]) for s in ("experience", "projects") for e in sel[s])


def measure(capacity):
    """A page that holds `capacity` bullets; the gap shrinks a tenth per missing bullet."""
    return lambda sel: (1 if _lines(sel) <= capacity else 2, max(0, capacity - _lines(sel)) / 10)


def test_fill_skips_what_spills_and_takes_what_still_fits():
    big = {"section": "projects", "id": "p2", "tech": [], "bullets": [b("p2.1"), b("p2.2"), b("p2.3")]}
    small = {"section": "experience", "id": "job", "bullets": [b("job.3")]}
    sel, taken, gap = pack.fill(SEL, [big, small], measure(6), min_gap=0.05)
    assert taken == [small] and _lines(sel) == 5 and gap == 0.1


def test_a_page_the_caller_just_rendered_is_not_measured_again():
    seen = []

    def counting(sel):
        seen.append(_lines(sel))
        return measure(6)(sel)
    items = [{"section": "experience", "id": "job", "bullets": [b(f"job.{n}")]} for n in (3, 4)]
    pack.fill(SEL, items, counting, min_gap=0.05)
    assert seen[0] == 4, "without `known`, the starting page is measured first"
    seen.clear()
    sel, taken, gap = pack.fill(SEL, items, counting, min_gap=0.05, known=measure(6)(SEL))
    assert seen == [5, 6] and len(taken) == 2 and gap == 0.0


def test_fill_stops_once_the_gap_is_closed():
    items = [{"section": "experience", "id": "job", "bullets": [b(f"job.{n}")]} for n in (3, 4, 5)]
    sel, taken, gap = pack.fill(SEL, items, measure(6), min_gap=0.15)
    assert len(taken) == 1 and gap <= 0.15


def test_a_spilled_page_is_not_filled():
    item = {"section": "experience", "id": "job", "bullets": [b("job.3")]}
    sel, taken, _ = pack.fill(SEL, [item], measure(2), min_gap=0.0)
    assert sel is SEL and taken == []


def test_a_reserve_item_that_fails_validation_is_dropped_not_fatal():
    good = {"section": "experience", "id": "job", "bullets": [b("job.3")]}
    bad = {"section": "experience", "id": "job", "bullets": [b("nope.1")]}

    def validate(sel):
        if any(s.startswith("nope") for e in sel["experience"] for x in e["bullets"] for s in x["sources"]):
            raise ValueError("unknown source")

    assert pack.usable(SEL, [bad, good], validate) == [good]


def test_bullets_about_one_thing_are_kept_together_in_their_order():
    """An Lumen entry read retail chatbot, document agent, retail chatbot (6 of 68 drafts)."""
    bs = [b("e.1", text="r1") | {"about": "Retail chatbot"}, b("e.2", text="d") | {"about": "document agent"},
          b("e.3", text="r2") | {"about": "retail chatbot "}, b("e.4", text="old")]
    assert [x["text"] for x in pack.grouped(bs, lambda x: x.get("about"))] == ["r1", "r2", "d", "old"]


def test_a_bullet_with_no_about_stays_where_it_is():
    bs = [b("e.1", text="a"), b("e.2", text="b") | {"about": "x"}, b("e.3", text="c")]
    assert [x["text"] for x in pack.grouped(bs, lambda x: x.get("about"))] == ["a", "b", "c"]


def test_a_reserve_bullet_joins_its_own_project_not_the_bottom():
    sel = {**SEL, "experience": [{"id": "job", "bullets": [b("job.1", text="r1") | {"about": "chatbot"},
                                                           b("job.2", text="d") | {"about": "agent"}]}]}
    out = pack.apply_reserve(sel, {"section": "experience", "id": "job",
                                   "bullets": [b("job.3", text="r2") | {"about": "chatbot"}]})
    assert [x["text"] for x in out["experience"][0]["bullets"]] == ["r1", "r2", "d"]
