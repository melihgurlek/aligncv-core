"""How often does the requirement check agree with Deniz's own call? Run after any change to the
requirement rules or the content bank.

    uv run python scripts/eval_requirements.py [--label NAME] [--recorded] [--jobs 4]

radar/eval_requirements.csv holds requirements from postings the Radar read, each with the call
Deniz made himself (`you_say`) and the one this scores against (`truth`): his call, except where
it was adjudicated (`truth_why` says why), and "n/a" for lines no resume can show, which the
fit verdict leaves out anyway.

Each posting is read again with tailor.assess(), exactly as the Radar reads it, and each labelled
requirement is matched to the closest line of the new read. `--recorded` scores the answers saved
in the file instead (`ai_said`), with no calls. Results go to build/eval/<label>.json; every call
is logged to usage.jsonl like any other.

The model is not deterministic: a single run can move by a row or two with nothing changed. Run
twice before reading a difference of one or two.
"""
from __future__ import annotations

import argparse
import csv
import difflib
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
FILE = ROOT / "radar" / "eval_requirements.csv"
OUT = ROOT / "build" / "eval"
# Below this the closest line of a new read is a different requirement, not a rewording of it.
SAME_LINE = 0.5


def rows() -> list[dict]:
    with FILE.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def closest(text: str, reqs: list[dict]) -> tuple[dict | None, float]:
    """The requirement in a new read that is this one, reworded or not."""
    best, score = None, 0.0
    for r in reqs:
        s = difflib.SequenceMatcher(None, text.lower(), r["text"].lower()).ratio()
        if s > score:
            best, score = r, s
    return (best, score) if score >= SAME_LINE else (None, score)


def score(results: list[dict]) -> dict:
    """Agreement on the rows a verdict counts (truth is not n/a), and where the misses lean."""
    counted = [r for r in results if r["truth"] != "n/a"]
    found = [r for r in counted if r["model"] is not None]
    agree = [r for r in found if r["model"] == r["truth"]]
    rank = {"unmet": 0, "partial": 1, "met": 2}
    strict = [r for r in found if rank[r["model"]] < rank[r["truth"]]]
    generous = [r for r in found if rank[r["model"]] > rank[r["truth"]]]
    return {"counted": len(counted), "matched": len(found), "agree": len(agree),
            "too_strict": len(strict), "too_generous": len(generous)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="run")
    ap.add_argument("--recorded", action="store_true", help="score the saved ai_said, no calls")
    ap.add_argument("--jobs", type=int, default=4)
    a = ap.parse_args()

    labelled = rows()
    if a.recorded:
        results = [{**r, "model": r["ai_said"], "model_text": r["requirement"], "evidence": r["ai_evidence"]}
                   for r in labelled]
    else:
        from aligncv import app as A
        from aligncv import radar as R
        from aligncv import tailor as T
        from aligncv.render import load_bank

        bank, prov = load_bank(), A.provider()
        store = R.load_store()["postings"]
        keys = list(dict.fromkeys(r["key"] for r in labelled))
        before = sum(1 for _ in T.USAGE_LOG.open()) if T.USAGE_LOG.exists() else 0

        def read(k: str) -> list[dict]:
            out = T.assess(R.posting_text(store[k]), bank=bank, provider=prov)
            return [q.model_dump() for q in out.requirements]

        with ThreadPoolExecutor(a.jobs) as ex:
            reads = dict(zip(keys, ex.map(read, keys)))
        results = []
        for r in labelled:
            q, s = closest(r["requirement"], reads[r["key"]])
            results.append({**r, "model": q and q["met"], "model_text": q and q["text"],
                            "evidence": q and q["evidence"], "similarity": round(s, 2)})
        lines = T.USAGE_LOG.read_text(encoding="utf-8").splitlines()[before:] if T.USAGE_LOG.exists() else []
        costs = [json.loads(x).get("usd") or 0 for x in lines if '"assess"' in x]
        print(f"cost: ${sum(costs):.3f} for {len(costs)} reads")

    s = score(results)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{a.label}.json").write_text(json.dumps({"score": s, "rows": results}, indent=2, ensure_ascii=False),
                                         encoding="utf-8")
    print(f"\n{a.label}: agree on {s['agree']} of {s['matched']} matched ({s['counted']} counted rows); "
          f"too strict {s['too_strict']}, too generous {s['too_generous']}")
    for i, r in enumerate(results, 1):
        if r["truth"] == "n/a" or r["model"] == r["truth"]:
            continue
        got = r["model"] or f"no match ({r.get('similarity')})"
        print(f"  {i:>2} truth {r['truth']:7} got {got:7} | {r['requirement'][:70]}")
        if r.get("evidence"):
            print(f"     {r['evidence'][:150]}")


if __name__ == "__main__":
    main()
