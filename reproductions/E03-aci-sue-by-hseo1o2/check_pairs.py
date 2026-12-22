"""Compare prepared smoke pairs to main inputs, then check fresh Docker environments.

Run in the pinned reproduction package. No model or grading API is called.
"""
import hashlib
import json
import os
from pathlib import Path
import sys

import yaml

sys.path.insert(0, str(Path.cwd()))
from scripts import run_experiment as runner

TASK = "pytest-dev__pytest-5262"
ROOT = Path("results/e03-prep")
MAIN = Path("results/reproduction")


def normalized(folder):
    native = yaml.safe_load((folder / "agent.yaml").read_text())
    if Path(native["agent"].pop("edit_audit_dir")) != (folder / "audit").resolve():
        raise ValueError(f"unexpected audit directory in {folder}")
    args = native["environment"]["run_args"]
    for i, arg in enumerate(args):
        if arg.startswith("type=bind,src="):
            source, target = arg.removeprefix("type=bind,src=").split(",target=")
            if not target.endswith(",readonly") or not Path(source).exists():
                raise ValueError(f"invalid mount in {folder}")
            args[i] = f"target={target}"
        elif arg == f"aci.experiment={folder.resolve()}":
            args[i] = "aci.experiment=<run>"
    # The Linux replacements move uv and Python to the end of the bind list.
    # Only normalize order for distinct, read-only, non-nested mount targets.
    slots = [i for i, arg in enumerate(args) if arg.startswith("target=")]
    paths = [Path(args[i][7:].split(",")[0]) for i in slots]
    if len(set(paths)) != len(paths) or any(parent in paths for path in paths for parent in path.parents):
        raise ValueError("ambiguous mount order")
    for i, target in zip(slots, sorted(args[i] for i in slots)):
        args[i] = target
    return native


def check(arm, seed):
    folder = ROOT / arm / f"seed{seed}"
    reference = MAIN / arm / f"seed{min(seed, 44)}"
    original = normalized(reference)
    original["model"]["model_kwargs"]["seed"] = seed
    if normalized(folder) != original:
        raise ValueError(f"unexpected configuration drift in {folder}")
    task, = json.loads((folder / "tasks.json").read_text())
    cohort = json.loads((reference / "tasks.json").read_text())
    if task["instance_id"] != TASK or task not in cohort or set(task) - set(runner.PUBLIC_FIELDS):
        raise ValueError("task mismatch")
    native = yaml.safe_load((folder / "agent.yaml").read_text())
    args = native["environment"]["run_args"]
    scope = f"pair-preflight-{os.getpid()}-{arm}-{seed}"
    args[args.index("--label") + 1] = f"aci.experiment={scope}"
    command = f'test "$(git rev-parse HEAD)" = {task["base_commit"]} && git status --porcelain'
    if arm == "sss":
        command += ' && test -r "$BASH_ENV" && test -x "$ACI_TOOL_PYTHON"'
    with runner.container_scope("docker", scope):
        runner.check_environment(runner.get_sb_environment(native, task), command, require_empty=True)
    digest = hashlib.sha256(json.dumps(original, sort_keys=True).encode()).hexdigest()
    return dict(arm=arm, seed=seed, reference_seed=min(seed, 44),
                normalized_config_sha256=digest, task_sha256=runner.sha(folder / "tasks.json"),
                clean_checkout=True)


if __name__ == "__main__":
    rows = [check(arm, seed) for seed in range(42, 47) for arm in ("base", "sss")]
    if len({row["task_sha256"] for row in rows}) != 1:
        raise ValueError("task changed across trials")
    Path(".local-runtime/pair-checks.json").write_text(json.dumps(rows, indent=2) + "\n")
