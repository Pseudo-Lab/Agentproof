"""Offline W8 verifier: re-computes W8 Ablation, pass^3, and Cost tables from results/w8/."""
from __future__ import annotations

import json
import math
from pathlib import Path

W8_DIR = Path(__file__).resolve().parents[2] / "results" / "w8"


def std_sample(vals: list[float]) -> float:
    if len(vals) < 2:
        return 0.0
    m = sum(vals) / len(vals)
    return math.sqrt(sum((x - m) ** 2 for x in vals) / (len(vals) - 1))


def summarize_run(run_id: str) -> None:
    rdir = W8_DIR / run_id
    summary = json.loads((rdir / "summary.json").read_text(encoding="utf-8-sig"))
    rows = [json.loads(l) for l in (rdir / "trials.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    print(f"\n=== {run_id} ===")
    for cond in ("baseline", "intervention"):
        c = summary["conditions"][cond]
        sub = [r for r in rows if r["condition"] == cond]
        reps = sorted({r["repeat_id"] for r in sub})
        rep_rates = [
            100.0 * sum(r["status"] == "success" for r in sub if r["repeat_id"] == rep)
            / sum(1 for r in sub if r["repeat_id"] == rep)
            for rep in reps
        ]
        tot_tok = c["metrics"]["input_tokens"]["total"] + c["metrics"]["output_tokens"]["total"]
        tot_cost = c["metrics"]["cost_usd"]["total"]
        cps = f"${tot_cost / c['successes']:.5f}" if c["successes"] else "N/A"
        rep_str = " · ".join(f"r{rep} {rate:.1f}%" for rep, rate in zip(reps, rep_rates))
        all_rep = f"{c['all_repeats_success_tasks']}/{c['tasks']} ({100*c['all_repeats_success_rate']:.1f}%)"
        print(
            f"  {cond:12s}: {100*c['success_rate']:5.1f}% ({c['successes']}/{c['trials']}) "
            f"| {rep_str} (SD {std_sample(rep_rates):.1f}%p) "
            f"| all_rep={all_rep} | {tot_tok:,} tok / ${tot_cost:.5f} | $/win={cps}"
        )


def main() -> None:
    for run_id in (
        "alfworld-11tasks-r2",
        "alfworld-pass3-5tasks-r3",
        "alfworld-ablation-precheck-4tasks-r2",
        "swebench-10tasks-r2",
        "swebench-pass3-3tasks-r3",
        "swebench-ablation-v1-3tasks-r2",
    ):
        summarize_run(run_id)


if __name__ == "__main__":
    main()
