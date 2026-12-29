"""Run paired SWE-Bench Pro V2 baseline vs. contrastive-filtered-memory evaluation."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

root = Path(__file__).resolve().parent
sys.path.insert(0, str(root))
sys.path.insert(0, str(root.parent / "followup_swe_pro_v2"))

from contrastive_filter import run_contrastive_filter
from run_experiment import HERE, TASKS, image_digest, official_blob, run_arm


def get_api_key() -> str:
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as rk:
            key, _ = winreg.QueryValueEx(rk, "OPENROUTER_API_KEY")
    if not key or "\n" in key or "\r" in key:
        raise ValueError("Invalid or missing OPENROUTER_API_KEY")
    return key


def resolve_task(short: str) -> Path:
    matches = list(TASKS.glob(f"*{short}*"))
    if len(matches) != 1:
        raise ValueError(f"Expected 1 task matching {short}, found {len(matches)}: {matches}")
    return matches[0]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", required=True, help="Short task hash, e.g. 5cef49ff30, 99029144b5, cc360cd4a3")
    parser.add_argument("--source-episode", type=Path, required=True, help="Path to unmodified official-pass episode.json")
    parser.add_argument("--max-actions", type=int, default=20)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--version", choices=("v1", "v2"), default="v1")
    parser.add_argument("--model", default="google/gemma-4-31b-it")
    args = parser.parse_args()

    if args.model != "google/gemma-4-31b-it":
        import urllib.request
        import run_experiment as rexp
        rexp.MODEL = args.model

        def _custom_api(api_key, messages, max_tokens, *, evidence_fields=None):
            payload = {
                "model": args.model, "messages": messages, "temperature": 0, "max_tokens": max_tokens,
                "usage": {"include": True},
                "response_format": {"type": "json_schema", "json_schema": {
                    "name": "coding_action", "strict": True, "schema": {
                        "type": "object", "properties": {"remaining_requirement": {"type": "string"},
                                                         "command": {"type": "string"}},
                        "required": ["remaining_requirement", "command"], "additionalProperties": False,
                    },
                }},
            }
            if evidence_fields is not None:
                schema = payload["response_format"]["json_schema"]["schema"]
                schema["properties"].update(evidence_fields)
                schema["required"].extend(evidence_fields)
            request = urllib.request.Request(
                "https://openrouter.ai/api/v1/chat/completions",
                data=json.dumps(payload).encode(),
                headers={"Authorization": "Bearer " + api_key, "Content-Type": "application/json"},
            )
            with urllib.request.urlopen(request, timeout=180) as response:
                return json.loads(response.read().decode())

        rexp.api = _custom_api

    task = resolve_task(args.task)
    image = image_digest(task)

    # Verify source episode passed official verifier
    source_ep = args.source_episode.resolve()
    source_grade = source_ep.parent / "grade.json"
    verdict = json.loads(source_grade.read_bytes())
    assert verdict["passed"], f"Source episode did not pass official verifier: {source_grade}"
    raw_memory_bytes = source_ep.read_bytes()

    instruction = official_blob(task, "instruction.md").decode("utf-8", errors="replace")
    api_key = get_api_key()

    folder_name = "contrastive_filter_v2" if args.version == "v2" else "contrastive_filter"
    if args.model != "google/gemma-4-31b-it":
        slug = args.model.split("/")[-1].replace(":", "_")
        folder_name = f"{folder_name}_{slug}"
    outdir = HERE / "results" / folder_name / args.task / f"r{args.repeat}"
    outdir.mkdir(parents=True, exist_ok=True)

    arms = ("baseline", "filtered") if args.repeat % 2 == 1 else ("filtered", "baseline")
    for arm in arms:
        arm_dir = outdir / arm
        if (arm_dir / "grade.json").exists():
            gd = json.loads((arm_dir / "grade.json").read_text(encoding="utf-8"))
            print(f"[skip] {arm_dir} already graded: passed={gd['passed']}", flush=True)
            continue

        policy_addendum = ""
        if arm == "filtered":
            filter_path = outdir / "filter_result.json"
            if filter_path.exists():
                fres = json.loads(filter_path.read_text(encoding="utf-8"))
            else:
                fres = run_contrastive_filter(api_key, instruction, raw_memory_bytes, version=args.version, model=args.model)
                fres["source_episode"] = str(source_ep)
                fres["source_task"] = verdict["task"]
                filter_path.write_text(json.dumps(fres, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            policy_addendum = fres["policy_addendum"]

        if (arm_dir / "arm_error.json").exists():
            print(f"[skip] {arm_dir} previously errored", flush=True)
            continue

        try:
            run_arm(
                task,
                image,
                arm_dir,
                api_key,
                memory=None,
                policy_addendum=policy_addendum,
                max_actions=args.max_actions,
                repair_repetitive_output=True,
            )
        except Exception as exc:
            arm_dir.mkdir(parents=True, exist_ok=True)
            (arm_dir / "arm_error.json").write_text(
                json.dumps({"arm": arm, "error": str(exc)}, indent=2) + "\n",
                encoding="utf-8",
            )
            print(f"[error] {arm_dir}: {exc}", flush=True)


if __name__ == "__main__":
    main()
