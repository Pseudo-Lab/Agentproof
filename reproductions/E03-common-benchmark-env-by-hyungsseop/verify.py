"""Offline verifier for reproductions/E03-common-benchmark-env-by-hyungsseop/.

Run from the repository root (Python standard library only, no API calls):
    python3 reproductions/E03-common-benchmark-env-by-hyungsseop/verify.py
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
EXP = REPO / "experiments" / "E03-common-benchmark-env"
SRC = EXP / "src"

SECRET_RE = re.compile(r"sk-[A-Za-z0-9_-]{10,}|sk-or-v1-[A-Za-z0-9]{10,}|C:\\Users\\[^\\]+")


def main() -> int:
    summary_path = HERE / "verification_summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8"))

    # 1. Check no secrets or personal host paths leaked in submission files
    for path in sorted(HERE.iterdir()):
        if path.is_file() and path.name != "verify.py":
            text = path.read_text(encoding="utf-8")
            m = SECRET_RE.search(text)
            assert m is None, f"Disallowed token/path in {path.name}: {m.group(0)}"

    # 2. Verify source inventory & syntax compilation against experiments/E03-common-benchmark-env/src
    py_files = sorted(
        p for p in SRC.rglob("*.py")
        if ".venv" not in p.parts and "__pycache__" not in p.parts
    )
    inv = summary["checks"]["source_inventory"]
    assert len(py_files) == inv["total_py_files"], (
        f"Expected {inv['total_py_files']} .py files, found {len(py_files)}"
    )

    stubs_found: list[str] = []
    for p in py_files:
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        rel = p.relative_to(SRC).as_posix()
        has_nie = any(
            isinstance(node, ast.Raise)
            and isinstance(node.exc, ast.Call)
            and isinstance(node.exc.func, ast.Name)
            and node.exc.func.id == "NotImplementedError"
            for node in ast.walk(tree)
        )
        if has_nie:
            stubs_found.append(rel)

    assert sorted(stubs_found) == sorted(inv["unimplemented_stub_modules"]), (
        f"Stub mismatch: {stubs_found} != {inv['unimplemented_stub_modules']}"
    )

    # 3. Verify configs/*.json parse cleanly
    for rel_cfg in inv["configs_valid_json"]:
        json.loads((EXP / rel_cfg).read_text(encoding="utf-8"))

    # 4. Verify dataset SHA-256 hashes recorded in verification_summary.json match data/README.md
    readme_text = (EXP / "data" / "README.md").read_text(encoding="utf-8")
    for fname, info in summary["checks"]["datasets"].items():
        if "sha256" in info:
            assert info["sha256"] in readme_text, f"SHA-256 for {fname} not found in data/README.md"

    print(
        f"OK: verified {len(py_files)} source files, {len(stubs_found)} TODO stub modules, "
        f"{len(inv['configs_valid_json'])} config files, and dataset SHA-256 checksums."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
