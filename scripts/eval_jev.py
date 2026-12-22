"""Does Jev (TypeSafe's decision model, on OpenRouter) make Deniz's met / partial / unmet call
as well as the LLM does? Same file, same scoring as scripts/eval_requirements.py.

    uv run python scripts/eval_jev.py [--label NAME] [--with-posting]

One request per posting: the state is the content bank (and with --with-posting, the posting
itself), and each labelled requirement from that posting is one Choice question. Jev returns a
probability per option and no text, so there is no evidence line to read, only the call.
Needs OPENROUTER_API_KEY in .env. Results go to build/eval/<label>.json.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.eval_requirements import OUT, rows, score  # noqa: E402

URL = "https://openrouter.ai/api/alpha/decisions"
MODEL = os.environ.get("JEV_MODEL", "typesafe/jev-1.13")

# The three calls, in the words of tailor.REQUIREMENT_RULES, cut to what decides them.
CRITERIA = {
    "met": "Something in the content bank genuinely backs the whole requirement. When the line names "
           "examples ('such as', 'like', 'e.g.', 'or', 'or similar'), one named item backed is enough. "
           "Where the applicant must be based, on-site days and travel are checked against the "
           "profile's location and availability.",
    "partial": "Only part of a requirement joined with 'and' is backed, or the bank shows clearly "
               "transferable experience doing the same kind of work. A number of years that the "
               "bank does not reach is not partial.",
    "unmet": "Nothing in the bank backs it: no overlap, a different named tool (React is not Vue), "
             "loosely related work, or only an interest in learning it.",
}


def key() -> str:
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        if line.startswith("OPENROUTER_API_KEY="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise SystemExit("OPENROUTER_API_KEY is not in .env")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="jev")
    ap.add_argument("--with-posting", action="store_true", help="put the posting text in the state too")
    ap.add_argument("--jobs", type=int, default=4)
    a = ap.parse_args()

    from aligncv import radar as R
    from aligncv.render import load_bank

    bank = {k: v for k, v in load_bank().items() if k != "never_claim"}
    store = R.load_store()["postings"]
    labelled = rows()
    by_posting: dict[str, list[int]] = {}
    for i, r in enumerate(labelled):
        by_posting.setdefault(r["key"], []).append(i)
    auth = {"Authorization": f"Bearer {key()}"}

    def ask(k: str) -> tuple[dict, float, float]:
        state = {"content_bank": yaml.safe_dump(bank, allow_unicode=True, sort_keys=False),
                 "job": f"{store[k]['title']} at {store[k].get('company') or ''}"}
        if a.with_posting:
            state["posting"] = R.posting_text(store[k])
        questions = {f"r{i}": {"type": "choice",
                               "instructions": "Does the applicant's content bank meet this job requirement? "
                                               f"Requirement: {labelled[i]['requirement']}",
                               "criteria": CRITERIA}
                     for i in by_posting[k]}
        t0 = time.perf_counter()
        resp = httpx.post(URL, headers=auth, timeout=120,
                          json={"model": MODEL, "state": state, "questions": questions})
        resp.raise_for_status()
        body = resp.json()
        return body["answers"], (body.get("usage") or {}).get("cost") or 0.0, time.perf_counter() - t0

    with ThreadPoolExecutor(a.jobs) as ex:
        got = dict(zip(by_posting, ex.map(ask, by_posting)))

    results = []
    for k, (answers, _, _) in got.items():
        for i in by_posting[k]:
            ans = answers[f"r{i}"]
            results.append({**labelled[i], "model": ans["choice"], "confidence": ans.get("confidence"),
                            "probabilities": ans.get("probabilities"), "row": i + 1})
    results.sort(key=lambda r: r["row"])
    cost = sum(c for _, c, _ in got.values())
    secs = sorted(s for _, _, s in got.values())

    s = score(results)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{a.label}.json").write_text(json.dumps({"score": s, "cost": cost, "rows": results},
                                                    indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"cost: ${cost:.4f} for {len(got)} requests; median {secs[len(secs) // 2]:.1f}s a request")
    print(f"\n{a.label}: agree on {s['agree']} of {s['matched']} matched ({s['counted']} counted rows); "
          f"too strict {s['too_strict']}, too generous {s['too_generous']}")
    for r in results:
        if r["truth"] == "n/a" or r["model"] == r["truth"]:
            continue
        print(f"  {r['row']:>2} truth {r['truth']:7} got {r['model']:7} conf {r['confidence']:.2f} | "
              f"{r['requirement'][:70]}")


if __name__ == "__main__":
    main()
