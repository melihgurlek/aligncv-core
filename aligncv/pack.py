"""Fill a short page from the model's ranked reserve, by measuring rather than asking.

The fill used to be a second model call told "add the next most relevant thing", which guessed
at a length it could not see: 9 of 13 drafts paid a 40-80s call for it, and some still came back
short or spilled. A render is one second. So the model hands over, with the draft, the next few
things it would add, best first, and this tries them against the real PDF.

Pure apart from the `measure` callback, so it is tested without tectonic.
"""
from __future__ import annotations

import copy
from typing import Callable

# (pages, bottom gap fraction) of a selection once rendered
Measure = Callable[[dict], tuple[int, float]]


def grouped(bullets: list, about: Callable) -> list:
    """The bullets with each `about` gathered where it first appears, order otherwise kept.

    An entry covering two projects read retail, document agent, retail. A bullet with no
    `about` (older drafts, hand edits) stays where it is.
    """
    keys = [(about(b) or "").strip().casefold() or i for i, b in enumerate(bullets)]
    first = {}
    for i, k in enumerate(keys):
        first.setdefault(k, i)
    return [b for _, _, b in sorted(((first[k], i, b) for i, (k, b) in enumerate(zip(keys, bullets))),
                                    key=lambda t: t[:2])]


def apply_reserve(selection: dict, item: dict) -> dict | None:
    """The selection with one reserve item added, or None when it would add nothing.

    One more bullet on an entry already on the page, or a whole entry that is not. A new entry
    needs two bullets: a lone bullet under a heading reads as an afterthought, and a page filled
    with one is worse than a page left short.
    """
    section, bullets = item["section"], item.get("bullets") or []
    sel = copy.deepcopy(selection)
    entries = sel.setdefault(section, [])
    existing = next((e for e in entries if e["id"] == item["id"]), None)
    if existing is not None:
        cited = {s for b in existing["bullets"] for s in b["sources"]}
        # A point already on the page, reworded, is padding rather than content.
        fresh = [b for b in bullets if not set(b["sources"]) <= cited]
        if not fresh:
            return None
        # Beside its own project rather than at the bottom, under a different one.
        existing["bullets"] = grouped(existing["bullets"] + copy.deepcopy(fresh),
                                      lambda b: b.get("about", ""))
        return sel
    if len(bullets) < 2:
        return None
    entry = {"id": item["id"], "bullets": copy.deepcopy(bullets)}
    if section == "projects":
        entry["tech"] = list(item.get("tech") or [])
    entries.append(entry)
    return sel


def usable(selection: dict, reserve: list[dict], validate: Callable[[dict], None]) -> list[dict]:
    """The reserve items that pass the validator, each checked on its own.

    One bad citation in the reserve must not throw away a draft whose page is valid: the reserve
    is an offer, so a bad item is dropped, never retried for.
    """
    keep = []
    for item in reserve:
        sel = apply_reserve(selection, item)
        if sel is None:
            continue
        try:
            validate(sel)
        except ValueError:
            continue
        keep.append(item)
    return keep


def fill(selection: dict, reserve: list[dict], measure: Measure,
         min_gap: float, known: tuple[int, float] | None = None) -> tuple[dict, list[dict], float]:
    """Add reserve items in rank order while the page is short, keeping each that still fits.

    An item that spills is skipped rather than ending the fill: a long entry that does not fit
    can sit above a single bullet that does. Returns the selection, the items it took, and the
    gap it ends on. `known` is the (pages, gap) of `selection` when the caller has just rendered
    it, which saves measuring it again: a measure is a second of tectonic.
    """
    pages, gap = known if known is not None else measure(selection)
    taken: list[dict] = []
    if pages != 1:
        return selection, taken, gap
    for item in reserve:
        if gap <= min_gap:
            break
        cand = apply_reserve(selection, item)
        if cand is None:
            continue
        p, g = measure(cand)
        if p == 1:
            selection, gap = cand, g
            taken.append(item)
    return selection, taken, gap
