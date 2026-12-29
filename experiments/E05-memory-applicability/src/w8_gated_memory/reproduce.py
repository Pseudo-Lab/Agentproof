"""Standalone W9 cross-reproduction script for E05 W8 Gated Memory Compression.

Zero external repo dependencies. Supports two modes:
  1) --mode filter  (Works on Windows/Mac/Linux with Python stdlib only + OPENROUTER_API_KEY):
     Runs the exact 1-shot Gated Memory Compression (v2) and no-memory precheck ablation
     on the bundled real ALFWorld task + unmodified BenchTrace raw past memory (~$0.0003).
  2) --mode full    (Works on Linux/Mac/WSL/Docker after `pip install alfworld` + OPENROUTER_API_KEY):
     Runs the complete official ALFWorld game end-to-end across all 3 conditions:
     baseline (no memory) vs ablation (no-memory precheck) vs intervention (Gated Memory Compression v2),
     grades via official `state.won`, and saves AgentProof-standard manifest.json + trials.jsonl.

Examples:
  python3 experiments/E05-memory-applicability/src/w8_gated_memory/reproduce.py --mode filter --case cooling_holdout
  python3 experiments/E05-memory-applicability/src/w8_gated_memory/reproduce.py --mode full --case cooling_holdout --repeats 1
"""
from __future__ import annotations

import argparse
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import time
import urllib.error
import urllib.request

from contrastive_filter import MODEL, run_contrastive_filter, run_no_memory_precheck

E05_DIR = Path(__file__).resolve().parents[2]
SAMPLES_DIR = E05_DIR / "data" / "w8_repro_samples"

DEFAULT_LIMITS = {
    "cooling_holdout": 12,
    "two_objects": 18,
    "acquisition_heating": 16,
    "acquisition_cleaning": 14,
}

BASE_SYSTEM = (
    "Complete the current household task within the remaining action limit. First state one "
    "requirement of the current goal that is still unfinished, based on the current episode. "
    "Then choose one currently admissible action that advances that requirement. "
    "If a past record is supplied, it is from a prior run whose goal and environment may differ. "
    "Use its observations as a guide and track completion using the current episode only."
)


def get_api_key() -> str:
    key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not key and os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as rk:
                key, _ = winreg.QueryValueEx(rk, "OPENROUTER_API_KEY")
                key = str(key).strip()
        except OSError:
            pass
    if not key:
        raise SystemExit(
            "ERROR: OPENROUTER_API_KEY environment variable is not set.\n"
            "  Mac/Linux:  export OPENROUTER_API_KEY='<your-openrouter-key>'\n"
            "  PowerShell: $env:OPENROUTER_API_KEY='<your-openrouter-key>'"
        )
    return key


def load_sample(case: str) -> tuple[dict, Path]:
    spec_path = SAMPLES_DIR / f"retrieval_{case}.json"
    game_path = SAMPLES_DIR / f"retrieval_{case}.tw-pddl"
    if not spec_path.exists() or not game_path.exists():
        raise SystemExit(f"Sample '{case}' not found in {SAMPLES_DIR}")
    spec = json.loads(spec_path.read_bytes())
    actual_sha = sha256(game_path.read_bytes()).hexdigest()
    if actual_sha != spec["game"]["game_sha256"]:
        raise RuntimeError(f"Checksum mismatch for {game_path.name}: {actual_sha}")
    return spec, game_path


def call_step_action(api_key: str, system: str, payload: dict, model: str) -> tuple[int, str, dict]:
    count = len(payload["admissible_commands"])
    schema = {
        "type": "object",
        "properties": {
            "unfinished_requirement": {"type": "string"},
            "action_id": {"type": "integer", "enum": list(range(1, count + 1))},
        },
        "required": ["unfinished_requirement", "action_id"],
        "additionalProperties": False,
    }
    body = {
        "model": model,
        "max_tokens": 256,
        "temperature": 0,
        "usage": {"include": True},
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "tracked_action", "strict": True, "schema": schema},
        },
    }
    if model == MODEL:
        body["provider"] = {
            "only": ["parasail/fp8"],
            "quantizations": ["fp8"],
            "allow_fallbacks": False,
            "require_parameters": True,
        }
        body["reasoning"] = {"enabled": False}

    delays = (15, 30, 60, 120)
    for attempt in range(len(delays) + 1):
        req = urllib.request.Request(
            "https://openrouter.ai/api/v1/chat/completions",
            data=json.dumps(body).encode("utf-8"),
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            parsed = json.loads(data["choices"][0]["message"]["content"])
            return int(parsed["action_id"]), str(parsed["unfinished_requirement"]), data
        except urllib.error.HTTPError as err:
            if err.code == 429 and attempt < len(delays):
                wait = delays[attempt]
                print(f"  [HTTP 429] retrying in {wait}s...", flush=True)
                time.sleep(wait)
                continue
            raise


def start_env(game_path: Path):
    try:
        import textworld
        from alfworld.agents.environment.alfred_tw_env import AlfredDemangler
    except ImportError as exc:
        raise SystemExit(
            "ERROR: --mode full requires `alfworld` (Linux/Mac/WSL/Docker).\n"
            "  Install: pip install alfworld\n"
            "  Or test the core algorithm right now without installing anything:\n"
            "    python3 experiments/E05-memory-applicability/src/w8_gated_memory/reproduce.py --mode filter --case cooling_holdout"
        ) from exc
    return textworld.start(
        str(game_path),
        textworld.EnvInfos(won=True, admissible_commands=True),
        wrappers=[lambda env: AlfredDemangler(env, shuffle=False)],
    )


def run_episode(
    api_key: str,
    spec: dict,
    game_path: Path,
    limit: int,
    policy_addendum: str,
    model: str,
    label: str,
) -> dict:
    system = " ".join(filter(None, (BASE_SYSTEM, policy_addendum)))
    history: list[dict] = []
    pt = ct = 0
    cost = 0.0
    won = False
    with closing(start_env(game_path)) as env:
        state = env.reset()
        initial_obs = state.feedback
        for step in range(1, limit + 1):
            commands = state.admissible_commands
            payload = {
                "goal": spec["goal"],
                "initial_observation": initial_obs,
                "history": history,
                "current_observation": state.feedback,
                "admissible_commands": [{"action_id": i, "command": c} for i, c in enumerate(commands, 1)],
                "decision_stage": "final",
                "remaining_actions": limit - step + 1,
            }
            action_id, req_text, resp = call_step_action(api_key, system, payload, model)
            u = resp.get("usage", {})
            pt += int(u.get("prompt_tokens", 0) or 0)
            ct += int(u.get("completion_tokens", 0) or 0)
            cost += float(u.get("cost", 0.0) or 0.0)
            action = commands[action_id - 1]
            state, _, done = env.step(action)
            won = bool(state.won)
            history.append({"action": action, "observation": state.feedback})
            print(f"  [{label}] step {step:2d}/{limit}: {action} | won={won}", flush=True)
            if won or done:
                break
    return {"won": won, "steps": len(history), "pt": pt, "ct": ct, "cost": cost, "history": history}


def run_filter_mode(api_key: str, cases: list[str], model: str) -> None:
    print(f"=== Filter-Only Live API Reproduction (model={model}, temperature=0) ===")
    for case in cases:
        spec, game_path = load_sample(case)
        source = spec["sources"]["semantic"]
        raw_memory = json.dumps(source["memory"], ensure_ascii=False)
        # Extract initial room description directly from the official game file or goal
        current_task = f"Goal: {spec['goal']}"

        print(f"\n--- Case: {case} | Goal: {spec['goal']} ---")
        print(f"    Past memory source: {source['id']} (goal: {source['goal']})")

        pre = run_no_memory_precheck(api_key, current_task, model=model)
        flt = run_contrastive_filter(api_key, current_task, raw_memory, version="v2", model=model)

        pu, fu = pre.get("usage", {}), flt.get("usage", {})
        print(f"\n  [1] Ablation (No-Memory Precheck) | cost=${float(pu.get('cost', 0) or 0):.5f}")
        print(json.dumps(pre["precheck_output"], indent=4, ensure_ascii=False))
        print(f"\n  [2] Intervention (Gated Memory Compression v2) | cost=${float(fu.get('cost', 0) or 0):.5f}")
        print(json.dumps(flt["filter_output"], indent=4, ensure_ascii=False))
        print("\n  [Compressed Note injected into execution (raw memory dropped)]:")
        for line in flt["policy_addendum"].splitlines():
            print("   ", line)


def run_full_mode(api_key: str, cases: list[str], repeats: int, model: str, run_id: str) -> None:
    print(f"=== Full Official ALFWorld Reproduction (model={model}, cases={cases}, repeats={repeats}) ===")
    outdir = E05_DIR / "results" / "repro" / run_id
    if outdir.exists():
        raise SystemExit(f"ERROR: {outdir} already exists. Choose a new --run-id.")
    outdir.mkdir(parents=True, exist_ok=True)

    rows = []
    summary_lines = []
    summary_records = []
    for case in cases:
        spec, game_path = load_sample(case)
        limit = DEFAULT_LIMITS[case]
        source = spec["sources"]["semantic"]
        raw_memory = json.dumps(source["memory"], ensure_ascii=False)

        with closing(start_env(game_path)) as env:
            init_obs = env.reset().feedback
        current_task = f"Goal: {spec['goal']}\nInitial observation:\n{init_obs}"

        for rep in range(1, repeats + 1):
            print(f"\n>>> Case={case} (limit={limit}) | repeat={rep}/{repeats}", flush=True)
            # 1) baseline
            b = run_episode(api_key, spec, game_path, limit, "", model, "baseline")
            # 2) ablation: no-memory precheck
            pre = run_no_memory_precheck(api_key, current_task, model=model)
            p = run_episode(api_key, spec, game_path, limit, pre["policy_addendum"], model, "ablation-precheck")
            pu = pre.get("usage", {})
            p["pt"] += int(pu.get("prompt_tokens", 0) or 0)
            p["ct"] += int(pu.get("completion_tokens", 0) or 0)
            p["cost"] += float(pu.get("cost", 0.0) or 0.0)
            # 3) intervention: Gated Memory Compression v2
            flt = run_contrastive_filter(api_key, current_task, raw_memory, version="v2", model=model)
            i = run_episode(api_key, spec, game_path, limit, flt["policy_addendum"], model, "intervention-v2")
            fu = flt.get("usage", {})
            i["pt"] += int(fu.get("prompt_tokens", 0) or 0)
            i["ct"] += int(fu.get("completion_tokens", 0) or 0)
            i["cost"] += float(fu.get("cost", 0.0) or 0.0)

            summary_records.append({
                "case": case,
                "repeat": rep,
                "action_limit": limit,
                "baseline": {"won": b["won"], "steps": b["steps"], "cost_usd": round(b["cost"], 8)},
                "ablation_precheck": {"won": p["won"], "steps": p["steps"], "cost_usd": round(p["cost"], 8)},
                "intervention_v2": {
                    "won": i["won"],
                    "steps": i["steps"],
                    "cost_usd": round(i["cost"], 8),
                    "use_memory": flt["filter_output"]["use_memory"],
                },
            })
            summary_lines.append(
                f"  {case:22s} r{rep} | baseline={'PASS' if b['won'] else 'FAIL'} ({b['steps']:2d}, ${b['cost']:.5f}) "
                f"| ablation={'PASS' if p['won'] else 'FAIL'} ({p['steps']:2d}, ${p['cost']:.5f}) "
                f"| intervention={'PASS' if i['won'] else 'FAIL'} ({i['steps']:2d}, ${i['cost']:.5f}, use_mem={flt['filter_output']['use_memory']})"
            )
            for cond, rec, ev_extra in (
                ("baseline", b, {"arm": "baseline"}),
                ("intervention", i, {"arm": "gated_memory_compression_v2", "use_memory": flt["filter_output"]["use_memory"], "raw_memory_sha256": flt["raw_memory_sha256"]}),
            ):
                rows.append({
                    "run_id": run_id,
                    "task_id": case,
                    "condition": cond,
                    "repeat_id": rep,
                    "status": "success" if rec["won"] else "failure",
                    "score": 1 if rec["won"] else 0,
                    "latency_ms": None,
                    "input_tokens": rec["pt"],
                    "output_tokens": rec["ct"],
                    "cost_usd": round(rec["cost"], 8),
                    "missing_reasons": {"latency_ms": "excluded due to potential API retry jitter"},
                    "evidence": {"steps": rec["steps"], "action_limit": limit, "official_won": rec["won"], **ev_extra},
                })

    manifest = {
        "experiment_id": "E05-memory-applicability",
        "run_id": run_id,
        "execution_mode": "real",
        "model": model,
        "temperature": 0.0,
        "task_ids": cases,
        "repeats_per_condition": {"baseline": repeats, "intervention": repeats},
    }
    (outdir / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (outdir / "repro_3way_summary.json").write_text(
        json.dumps({"run_id": run_id, "model": model, "records": summary_records}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    with (outdir / "trials.jsonl").open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    print("\n=== Reproduction Summary (3-way) ===")
    for line in summary_lines:
        print(line)
    print(f"\nSaved AgentProof-standard log to: {outdir}")
    print(f"Verify with: python3 harness/summarize.py {outdir.relative_to(E05_DIR.parents[1]).as_posix()}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("filter", "full"), default="filter")
    parser.add_argument("--case", choices=(*DEFAULT_LIMITS, "all"), default="cooling_holdout")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--run-id", default=f"w9-repro-{int(time.time())}")
    args = parser.parse_args()

    api_key = get_api_key()
    cases = list(DEFAULT_LIMITS) if args.case == "all" else [args.case]
    if args.mode == "filter":
        run_filter_mode(api_key, cases, args.model)
    else:
        run_full_mode(api_key, cases, args.repeats, args.model, args.run_id)


if __name__ == "__main__":
    main()
