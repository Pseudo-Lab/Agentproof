"""Validate Docker tool observations, without Docker, model calls or dependencies."""
from pathlib import Path
import json
import sys

path = Path(sys.argv[1]) if len(sys.argv) == 2 else Path(__file__).with_name("tool_checks.jsonl")
rows = [json.loads(line) for line in path.read_text().splitlines()]
pairs = {(arm, i) for arm in ("base", "sss") for i in range(1, 6)}
if len(rows) != len(pairs) or {(r["method"], r["repetition"]) for r in rows} != pairs:
    raise ValueError("expected 5 fresh checks per arm")
for field in ("base_commit", "instance", "image", "patch_sha256"):
    if len({r[field] for r in rows}) != 1:
        raise ValueError(f"inconsistent {field}")
for r in rows:
    if r["instance"] != "pytest-dev__pytest-5262" or "config = _prepareconfig(args, plugins)" not in r["search"]:
        raise ValueError("unexpected task or missing search target")
    enhanced = r["method"] == "sss"
    if not (("def main(" in r["search"]) == r["search_context"] == enhanced):
        raise ValueError("unexpected scope context")
    if not (("+# E03_TOOL_PROBE" in r["edit"]) == r["edit_feedback"] == enhanced):
        raise ValueError("unexpected edit feedback")
for arm in ("base", "sss"):
    subset = [r for r in rows if r["method"] == arm]
    print(arm, "context", sum(r["search_context"] for r in subset),
          "feedback", sum(r["edit_feedback"] for r in subset),
          "seconds", round(sum(r["seconds"] for r in subset), 3))
print("Identical patch SHA-256", rows[0]["patch_sha256"])
