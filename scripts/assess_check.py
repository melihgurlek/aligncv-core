"""Does the Radar's first read reach the verdict a full draft reached? Run it on every saved posting.

    uv run python scripts/assess_check.py [--fast] [--jobs 4] [--limit K]

Reads each applications/*/*/job.md with tailor.assess() and sets the verdict beside the one stored
with the application, which came from a full draft. Writes nothing into applications/; results go
to build/assess/<model>.json. Every call is logged to usage.jsonl like any other.

The stored verdicts are not ground truth. They were made by whichever model drafted that day,
under whatever version of the rules was current, and a refine re-derives them. Read a mismatch
as "look at this posting", not as an error.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OUT = ROOT / "build" / "assess"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fast", action="store_true", help="read with the cheap model")
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()

    from aligncv import tailor as T
    from aligncv import app as A
    from aligncv.render import load_bank

    if a.fast:
        T.ASSESS_MODEL = "fast"
    prov = A.provider()
    model = {("openai", False): T.OPENAI_MODEL, ("openai", True): T.FAST_OPENAI_MODEL,
             ("anthropic", False): T.ANTHROPIC_MODEL, ("anthropic", True): T.FAST_ANTHROPIC_MODEL}[(prov, a.fast)]
    bank = load_bank()
    apps = sorted(A.APPS.glob("*/*/state.json"))
    if a.limit:
        apps = apps[:a.limit]
    before = sum(1 for _ in T.USAGE_LOG.open()) if T.USAGE_LOG.exists() else 0

    def one(f: Path) -> dict:
        s = json.loads(f.read_text(encoding="utf-8"))
        jd = (f.parent / "job.md").read_text(encoding="utf-8")
        t0 = time.perf_counter()
        try:
            out = T.assess(jd, bank=bank, provider=prov)
        except Exception as e:
            return {"app": f"{f.parent.parent.name}/{f.parent.name}", "error": str(e)[:200]}
        fit = T.fit_verdict(out.requirements)
        return {"app": f"{f.parent.parent.name}/{f.parent.name}", "role": s.get("role"),
                "secs": round(time.perf_counter() - t0, 1),
                "draft": s.get("fit", {}), "read": fit, "summary": out.summary, "pay": out.pay,
                "requirements": [r.model_dump() for r in out.requirements]}

    with ThreadPoolExecutor(a.jobs) as ex:
        rows = list(ex.map(one, apps))

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{model}.json").write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")

    weak = lambda f: f.get("headline") == "Weak fit"
    ok = [r for r in rows if "error" not in r]
    same = sum(r["draft"].get("headline") == r["read"]["headline"] for r in ok)
    same_call = sum(weak(r["draft"]) == weak(r["read"]) for r in ok)
    print(f"\n{model}: {len(ok)} read, {len(rows) - len(ok)} failed")
    print(f"{'application':52} {'full draft':30} {'first read':30} secs")
    for r in rows:
        if "error" in r:
            print(f"{r['app'][:52]:52} ERROR {r['error']}")
            continue
        mark = " " if r["draft"].get("headline") == r["read"]["headline"] else "*"
        print(f"{r['app'][:52]:52} {r['draft'].get('headline', '-')[:30]:30} {r['read']['headline'][:29]:29}{mark} {r['secs']}")
    if ok:
        print(f"\nsame verdict: {same} of {len(ok)}; same apply/skip call (Weak fit or not): {same_call} of {len(ok)}")
        print(f"median {sorted(r['secs'] for r in ok)[len(ok) // 2]}s per posting")
    rows_after = T.USAGE_LOG.read_text(encoding="utf-8").splitlines()[before:] if T.USAGE_LOG.exists() else []
    costs = [json.loads(x).get("usd") for x in rows_after if '"assess"' in x]
    if costs and all(c is not None for c in costs):
        print(f"cost: ${sum(costs):.3f} for {len(costs)} reads, ${sum(costs) / len(costs):.4f} each")


if __name__ == "__main__":
    main()
