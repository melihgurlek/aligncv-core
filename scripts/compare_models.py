"""Run a fresh first draft of every saved application with one OpenAI model, in scratch dirs.

    uv run python scripts/compare_models.py --model gpt-6-luna [--jobs 4] [--limit K]
    uv run python scripts/compare_models.py --report

Follows the same path as POST /api/apps (tailor -> to_selection_dict -> render_state with
retries), but never writes into applications/, content.yaml or settings.json. Output goes to
build/compare/<model>.json; --report folds all of those into build/compare/report.md.
"""
from __future__ import annotations

import argparse
import json
import shutil
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OUT = ROOT / "build" / "compare"

_local = threading.local()


def run_job(job_md: Path, model: str, T, A, bank: dict) -> dict:
    company, name = job_md.parent.parent.name, job_md.parent.name
    rec: dict = {"company": company, "name": name, "error": None}
    d = OUT / model / company / name
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    jd = job_md.read_text(encoding="utf-8")
    (d / "job.md").write_text(jd, encoding="utf-8")
    rows: list[dict] = []
    _local.rows = rows
    t0 = time.perf_counter()
    try:
        notes = A.read_notes(company)
        out = T.tailor(jd, bank=bank, company_notes=notes, provider="openai")
        state = {
            "company": company, "role": name, "url": "", "status": "draft",
            "selection": T.to_selection_dict(out.selection),
            "reserve": [r.model_dump() for r in getattr(out, "reserve", [])],
            "reasons": [r.model_dump() for r in out.reasons], "gaps": out.gaps.model_dump(),
            "fit": T.fit_verdict(out.gaps.requirements),
            "messages": [{"role": "assistant", "content": out.reply}], "pages": 0,
        }
        state = A.render_state(d, state, bank)
        msgs = [m["content"] for m in state["messages"]]
        rec["trims"] = sum("auto-trimmed" in m for m in msgs)
        # A fill that spilled to two pages was still a model call, even though it was thrown away.
        rec["fills"] = sum("auto-filled" in m or "filling it ran to two pages" in m for m in msgs)
        # Free: code measured and added what the draft held in reserve, no model call.
        rec["reserve_offered"] = len(getattr(out, "reserve", []))
        rec["reserve_fills"] = sum("filled the page from the reserve" in m for m in msgs)
        rec["final_pages"] = state["pages"]
        rec["bottom_gap_fraction"] = A.bottom_gap_fraction(d / "resume.pdf")
        rec["fit"] = state["fit"]
        rec["reasons"] = state["reasons"]
        rec["bullets"] = {
            sec: [{"id": it["id"], "bullets": [{"text": b["text"], "sources": b["sources"]}
                                               for b in it["bullets"]]} for it in state["selection"][sec]]
            for sec in ("experience", "projects")}
        rec["skills"] = state["selection"]["skills"]
    except Exception as e:  # one failure must not abort the run
        rec["error"] = f"{type(e).__name__}: {e}"
    rec["seconds"] = round(time.perf_counter() - t0, 1)
    kinds = [r["call"] for r in rows if r["model"] == model]
    rec["calls"] = {k: kinds.count(k) for k in ("tailor", "tailor-retry", "refine", "refine-retry")}
    rec["retries"] = rec["calls"]["tailor-retry"] + rec["calls"]["refine-retry"]
    costs = [r["usd"] for r in rows if r["model"] == model]
    rec["usd"] = None if (not costs or any(c is None for c in costs)) else round(sum(costs), 4)
    rec["tokens"] = {"in": sum(r["in"] for r in rows), "out": sum(r["out"] for r in rows)}
    return rec


def run(args) -> None:
    import aligncv.app as A
    import aligncv.tailor as T
    from aligncv.render import load_bank

    T.OPENAI_MODEL = args.model
    T.PROVIDER = "openai"
    A.provider = lambda: "openai"           # never reads settings.json
    T.USAGE_LOG = OUT / f"{args.model}.usage.jsonl"   # keep the real usage.jsonl clean
    OUT.mkdir(parents=True, exist_ok=True)
    orig = T.log_usage

    def capture(model, kind, inp, out, cached=0, secs=None):
        price = T.PRICES.get(model)
        usd = round((inp - cached) / 1e6 * price[0] + cached / 1e6 * price[0] * 0.1
                    + out / 1e6 * price[1], 6) if price else None
        getattr(_local, "rows", []).append(
            {"model": model, "call": kind, "in": inp, "out": out, "usd": usd, "secs": secs})
        orig(model, kind, inp, out, cached, secs)

    T.log_usage = capture
    bank = load_bank()
    jobs = sorted((ROOT / "applications").glob("*/*/job.md"))
    if args.limit:
        jobs = jobs[:args.limit]
    results = []
    with ThreadPoolExecutor(args.jobs) as ex:
        futs = {ex.submit(run_job, j, args.model, T, A, bank): j for j in jobs}
        for f in as_completed(futs):
            r = f.result()
            results.append(r)
            print(f"[done] {r['company']}/{r['name']} {r['seconds']}s pages={r.get('final_pages')} "
                  f"usd={r['usd']} err={r['error']}", flush=True)
    results.sort(key=lambda r: (r["company"], r["name"]))
    (OUT / f"{args.model}.json").write_text(
        json.dumps({"model": args.model, "jobs": results}, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"wrote {OUT / (args.model + '.json')}")


def report() -> None:
    data = {}
    for p in sorted(OUT.glob("*.json")):
        d = json.loads(p.read_text(encoding="utf-8"))
        data[d["model"]] = {(j["company"], j["name"]): j for j in d["jobs"]}
    lines = ["# Model comparison", "",
             "| model | jobs | median s | max s | extra calls (retry+trim+fill) | jobs w/ page-fit call "
             "| final pages != 1 | mean bottom gap | total usd | errors |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for m, jobs in data.items():
        js = list(jobs.values())
        ok = [j for j in js if not j["error"]]
        secs = [j["seconds"] for j in js]
        extra = sum(j.get("retries", 0) + j.get("trims", 0) + j.get("fills", 0) for j in ok)
        fitcalls = sum(1 for j in ok if j.get("trims", 0) + j.get("fills", 0) > 0)
        badpages = sum(1 for j in ok if j.get("final_pages") != 1)
        gaps = [j["bottom_gap_fraction"] for j in ok]
        usds = [j["usd"] for j in js]
        usd = "null" if any(u is None for u in usds) else f"${sum(usds):.2f}"
        lines.append(f"| {m} | {len(js)} | {statistics.median(secs):.0f} | {max(secs):.0f} | {extra} | "
                     f"{fitcalls} | {badpages} | {statistics.mean(gaps) if gaps else float('nan'):.3f} | "
                     f"{usd} | {len(js) - len(ok)} |")
    lines.append("")
    keys = sorted({k for jobs in data.values() for k in jobs})
    for company, name in keys:
        lines += [f"## {company} / {name}", ""]
        for m, jobs in data.items():
            j = jobs.get((company, name))
            if not j:
                continue
            if j["error"]:
                lines += [f"### {m}", f"ERROR: {j['error']} ({j['seconds']}s)", ""]
                continue
            lines += [f"### {m}",
                      f"{j['fit']['headline']} ({j['fit']['met']}/{j['fit']['total']} met) | "
                      f"{j['seconds']}s | pages {j['final_pages']} | gap {j['bottom_gap_fraction']:.2f} | "
                      f"retries {j['retries']} trims {j['trims']} fills {j['fills']} reserve-fills {j.get('reserve_fills', '-')} | usd {j['usd']}", ""]
            for sec in ("experience", "projects"):
                for it in j["bullets"][sec]:
                    lines.append(f"- **{it['id']}**")
                    lines += [f"  - {b['text']}  `[{', '.join(b['sources'])}]`" for b in it["bullets"]]
            lines.append("")
    (OUT / "report.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {OUT / 'report.md'}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--model")
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--report", action="store_true")
    a = ap.parse_args()
    if a.report:
        report()
    elif a.model:
        run(a)
    else:
        ap.error("--model or --report")
