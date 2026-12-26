"""Host launcher for ALFWorld contrastive-filtered-memory experiments."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

root = Path(__file__).resolve().parent
sys.path.insert(0, str(root.parent / "followup_alfworld_actions"))
from local_vm import GUEST, HERE, copy_files, ssh


def get_api_key() -> str:
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as rk:
            key, _ = winreg.QueryValueEx(rk, "OPENROUTER_API_KEY")
    if not key or "\n" in key or "\r" in key:
        raise ValueError("Invalid or missing OPENROUTER_API_KEY")
    return key


def fetch_dir(remote_dir: str, local_dir: Path) -> None:
    local_dir.mkdir(parents=True, exist_ok=True)
    key_path = HERE / "linux_vm" / "pilot_key"
    known_hosts = HERE / "linux_vm" / "known_hosts"
    subprocess.run(
        [
            "scp", "-r", "-P", "22242", "-i", str(key_path),
            "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=yes", f"-o", f"UserKnownHostsFile={known_hosts}",
            f"{GUEST}:{remote_dir}/.", str(local_dir),
        ],
        check=True,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True, help="Stem name, e.g. hot_cup, clean_transfer, two_objects, cooling_holdout, acquisition_heating")
    parser.add_argument("--source-key", default="semantic")
    parser.add_argument("--action-limit", type=int)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--version", choices=("v1", "v2"), default="v1")
    parser.add_argument("--precheck-only", action="store_true")
    args = parser.parse_args()

    spec_path = root / f"retrieval_{args.case}.json"
    game_path = root / f"retrieval_{args.case}.tw-pddl"
    spec = json.loads(spec_path.read_bytes())
    assert sha256(game_path.read_bytes()).hexdigest() == spec["game"]["game_sha256"]

    limit = args.action_limit or spec["reference_actions"] * 2
    if args.precheck_only:
        base_dir = "contrastive_filter_alf_precheck"
    else:
        base_dir = "contrastive_filter_alf_v2" if args.version == "v2" else "contrastive_filter_alf"
    rel_out = f"{base_dir}/{args.case}_limit{limit}_r{args.repeat}"
    remote_out = f"alfworld-actions/{rel_out}"
    local_out = root / rel_out

    copy_files(
        root / "contrastive_filter.py",
        root / "run_filtered_alf.py",
        spec_path,
        game_path,
        HERE / "run_hidden_location.py",
        f"{GUEST}:alfworld-actions/",
    )

    cmd_args = [
        "run_filtered_alf.py",
        "--spec", spec_path.name,
        "--source-key", args.source_key,
        "--action-limit", str(limit),
        "--repeat", str(args.repeat),
        "--version", args.version,
        "--outdir", rel_out,
    ]
    if args.precheck_only:
        cmd_args.append("--precheck-only")
    command = "cd ~/alfworld-actions && ~/alfworld-venv/bin/python -B " + shlex.join(cmd_args)
    key = get_api_key()
    ssh("IFS= read -r OPENROUTER_API_KEY && export OPENROUTER_API_KEY && " + command, data=(key + "\n").encode())
    fetch_dir(remote_out, local_out)
    print(f"Synced results to {local_out}", flush=True)


if __name__ == "__main__":
    main()
