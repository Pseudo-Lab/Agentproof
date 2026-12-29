"""Check E03's Docker tools without invoking a model or a grading service.

Run from experiments/E03-aci-sue/reproduction after preparing main.json.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import yaml

sys.path.insert(0, str(Path.cwd()))
from scripts import run_experiment as runner

ROOT = Path("results/reproduction")
RUNTIME = Path(".local-runtime").resolve()
INSTANCE = "pytest-dev__pytest-5262"
TARGET = "src/_pytest/config/__init__.py"
MARK = "E03_TOOL_PROBE"
COMMANDS = {
    "status": "git status --porcelain",
    "search": f"grep -n 'config = _prepareconfig(args, plugins)' {TARGET}",
    "edit": f"sed -i '/^def main(args=None, plugins=None):/i# {MARK}' {TARGET}",
    "patch": f"git diff --unified=0 -- {TARGET}",
}


def inventory():
    checks = {}
    for method in ("base", "sss", "codestruct", "sweagent"):
        for seed in (42, 43, 44):
            folder = ROOT / method / f"seed{seed}"
            rows = json.loads((folder / "tasks.json").read_text())
            ids = [row["instance_id"] for row in rows]
            if len(set(ids)) != 100 or len(rows) != 100 or INSTANCE not in ids:
                raise ValueError(folder)
            if any(set(r) - set(runner.PUBLIC_FIELDS) for r in rows):
                raise ValueError("unexpected task fields")
            native = yaml.safe_load((folder / "agent.yaml").read_text())
            if native["model"]["model_kwargs"]["seed"] != seed:
                raise ValueError("seed mismatch")
            checks[f"{method}/{seed}"] = runner.sha(folder / "tasks.json")
    if len(set(checks.values())) != 1:
        raise ValueError("different task data across conditions")
    return checks


def probe(method, repetition):
    folder = ROOT / method / "seed42"
    native = yaml.safe_load((folder / "agent.yaml").read_text())
    task, = [r for r in json.loads((folder / "tasks.json").read_text())
             if r["instance_id"] == INSTANCE]
    args = native["environment"]["run_args"]
    overrides = {
        "/opt/aci-python": RUNTIME / "cpython-3.12.11-linux-x86_64-gnu",
        "/usr/local/bin/uv": RUNTIME / "uv-linux/bin/uv",
    }
    for i, arg in enumerate(args):
        for target, source in overrides.items():
            if arg.endswith(f",target={target},readonly"):
                args[i] = f"type=bind,src={source},target={target},readonly"
    # Give each probe its own cleanup scope.
    scope = f"tool-probe-{os.getpid()}-{method}-{repetition}"
    args[args.index("--label") + 1] = "aci.experiment=" + scope
    image = runner.get_swebench_docker_image_name(task)
    image_id = subprocess.check_output(["docker", "image", "inspect", image,
                                        "--format", "{{.Id}}"], text=True).strip()
    start = time.monotonic()
    with runner.container_scope("docker", scope):
        env = runner.get_sb_environment(native, task)
        try:
            outputs = {}
            for name, cmd in COMMANDS.items():
                response = env.execute({"command": cmd})
                if response["returncode"] != 0:
                    raise RuntimeError(f"{name}: {response}")
                outputs[name] = response["output"]
        finally:
            runner.remove_environment(env)
    if outputs["status"].strip() or MARK not in outputs["patch"]:
        raise RuntimeError("unexpected initial status or missing patch")
    return dict(method=method, repetition=repetition, instance=INSTANCE,
                base_commit=task["base_commit"], image=image_id,
                seconds=round(time.monotonic() - start, 3),
                search_context="def main(" in outputs["search"],
                edit_feedback=MARK in outputs["edit"],
                patch_sha256=hashlib.sha256(outputs["patch"].encode()).hexdigest(),
                search=outputs["search"], edit=outputs["edit"])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--repeat", type=int, default=5)
    args = parser.parse_args()
    print("Task manifests:", inventory())
    with args.output.open("x") as stream:
        for i in range(1, args.repeat + 1):
            for method in (("base", "sss") if i % 2 else ("sss", "base")):
                record = probe(method, i)
                print(json.dumps(record, ensure_ascii=False), file=stream, flush=True)
                print(method, i, record["search_context"], record["edit_feedback"], flush=True)


if __name__ == "__main__":
    main()
