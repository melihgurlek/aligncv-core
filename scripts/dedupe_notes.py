"""Collapse rewordings in applications/*/company.md, keeping the first of each.

Notes written before apply_note learned to skip restatements piled up: Comet Games collected
eleven rewordings of two facts, and every one went into every request about the company. This
runs the same test the app now runs on each new note (restates: half the words shared) over the
notes already written, oldest first, so the earliest wording of each fact is the one kept.

    uv run python -m scripts.dedupe_notes           show what would go
    uv run python -m scripts.dedupe_notes --apply   rewrite the files, keeping a .bak of each
"""
import re
import shutil
import sys

from aligncv.app import APPS, restates


def dedupe(text: str, company: str) -> tuple[str, list[str]]:
    kept, dropped, out = [], [], []
    for line in text.splitlines():
        if not re.match(r"\s*- ", line):
            out.append(line)                     # headings or prose someone wrote by hand
            continue
        if restates(line, "\n".join(kept), company):
            dropped.append(line.strip())
            continue
        kept.append(line)
        out.append(line)
    cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip() + "\n"
    return cleaned, dropped


def main() -> None:
    apply = "--apply" in sys.argv
    total = 0
    for p in sorted(APPS.glob("*/company.md")):
        cleaned, dropped = dedupe(p.read_text(encoding="utf-8"), p.parent.name)
        if not dropped:
            continue
        total += len(dropped)
        print(f"{p.parent.name}: {len(dropped)} rewording(s) dropped")
        for d in dropped:
            print(f"    - {d[:110]}")
        if apply:
            shutil.copy2(p, p.with_suffix(".md.bak"))
            p.write_text(cleaned, encoding="utf-8")
    print(f"\n{total} dropped" + ("" if apply else " (dry run; --apply to rewrite)"))


if __name__ == "__main__":
    main()
