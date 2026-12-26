"""Run paired ALFWorld baseline vs. contrastive-filtered-memory evaluation."""
from __future__ import annotations

import argparse
from contextlib import closing
import json
import os
from pathlib import Path

from contrastive_filter import run_contrastive_filter, run_no_memory_precheck
from run import check, environment
from run_hidden_location import run_pair


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", type=Path, required=True)
    parser.add_argument("--source-key", default="semantic")
    parser.add_argument("--action-limit", type=int)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--version", choices=("v1", "v2"), default="v1")
    parser.add_argument("--precheck-only", action="store_true")
    parser.add_argument("--outdir", type=Path, required=True)
    args = parser.parse_args()

    spec = json.loads(args.spec.read_bytes())
    game = spec["game"]
    limit = args.action_limit or spec["reference_actions"] * 2
    check(game)

    source = spec["sources"][args.source_key]
    raw_memory_text = json.dumps(source["memory"], ensure_ascii=False)

    # Get initial room observation (unmodified official environment reset)
    with closing(environment(game)) as env:
        init_state = env.reset()
        init_obs = init_state.feedback

    key = os.environ["OPENROUTER_API_KEY"]
    args.outdir.mkdir(parents=True, exist_ok=True)

    # Alternate order by repeat parity to avoid order bias
    if args.precheck_only:
        arms = ("precheck",)
    else:
        arms = ("baseline", "filtered") if args.repeat % 2 == 1 else ("filtered", "baseline")

    for arm in arms:
        result_path = args.outdir / f"{arm}.json"
        log_path = args.outdir / f"{arm}.jsonl"
        if result_path.exists():
            print(f"[skip] {result_path} already exists", flush=True)
            continue

        policy_addendum = ""
        if arm == "precheck":
            pre_path = args.outdir / "precheck_result.json"
            if pre_path.exists():
                pres = json.loads(pre_path.read_text(encoding="utf-8"))
            else:
                current_task = f"Goal: {spec['goal']}\nInitial observation:\n{init_obs}"
                pres = run_no_memory_precheck(key, current_task)
                pre_path.write_text(json.dumps(pres, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            policy_addendum = pres["policy_addendum"]
        elif arm == "filtered":
            filter_path = args.outdir / "filter_result.json"
            if filter_path.exists():
                fres = json.loads(filter_path.read_text(encoding="utf-8"))
            else:
                current_task = f"Goal: {spec['goal']}\nInitial observation:\n{init_obs}"
                fres = run_contrastive_filter(key, current_task, raw_memory_text, version=args.version)
                fres["source_id"] = source.get("id")
                fres["source_goal"] = source.get("goal")
                filter_path.write_text(json.dumps(fres, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            policy_addendum = fres["policy_addendum"]

        plan = dict(
            goal=spec["goal"],
            task_type=spec["task_type"],
            source_id=source.get("id") if arm == "filtered" else None,
            memory=None,
            different_memory_goal=True,
        )
        run_pair(
            plan,
            game,
            spec["reference_actions"],
            key,
            log_path,
            result_path,
            track_goal=True,
            order=("none",),
            transferred=True,
            limit=limit,
            policy_addendum=policy_addendum,
        )
        res = json.loads(result_path.read_text(encoding="utf-8"))
        won = res["conditions"]["none"]["won"]
        steps = len(res["conditions"]["none"]["actions"])
        print(f"[{arm}] repeat={args.repeat} won={won} steps={steps}/{limit}", flush=True)


if __name__ == "__main__":
    main()
