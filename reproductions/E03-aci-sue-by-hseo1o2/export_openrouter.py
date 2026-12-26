"""Validate the E03 smoke runs and export public measurements, without network access."""

import hashlib
import json
import sys
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "harness"))
from summarize import summarize  # noqa: E402

ROOT = Path("results/e03-router")
TASK = "pytest-dev__pytest-5262"
MODEL = "google/gemma-4-31b-it"
ARMS = {"base": "baseline", "sss": "intervention"}


def read(path):
    return json.loads(path.read_text())


def require(condition, message):
    if not condition:
        raise ValueError(message)


def trial(label, calls, run_id):
    arm, seed_dir = label.split("/")
    seed = int(seed_dir[4:])
    folder = ROOT / label
    (task,) = read(folder / "tasks.json")
    require(
        task["instance_id"] == TASK and [task] == read(Path("results/e03-prep") / label / "tasks.json"),
        label,
    )
    traj = read(folder / "run" / TASK / f"{TASK}.traj.json")
    pred = read(folder / "run/preds.json")[TASK]
    info = traj["info"]
    model = info["config"]["model"]
    require(pred["model_name_or_path"] == model["model_name"] == "openai/" + MODEL, label)
    require(
        model["model_kwargs"]["seed"] == seed
        and info["config"]["agent"]["wall_time_limit_seconds"] == 600,
        label,
    )
    patch = pred["model_patch"]
    require(
        info["submission"] == patch
        and info["exit_status"] == traj["messages"][-1]["extra"]["exit_status"],
        label,
    )
    resp = [m["extra"]["response"] for m in traj["messages"] if "response" in m.get("extra", {})]
    require(len(resp) == len(calls) == info["model_stats"]["api_calls"] > 0, f"{label} call count")
    for r, c in zip(resp, calls, strict=True):
        u = r["usage"]
        require(r["provider"] == c["provider"] == "CoreWeave" and c["model"] == MODEL, label)
        require(
            (u["prompt_tokens"], u["completion_tokens"], u["cost"])
            == (c["prompt"], c["completion"], c["amount"]),
            f"{label} usage",
        )
    evaluation = folder / "evaluation"
    (agg,) = [
        read(p) for p in evaluation.glob("*.json") if p.name != "tasks.json" and "resolved_ids" in read(p)
    ]
    require(not agg["error_ids"] and not agg["incomplete_ids"], f"{label} grading incomplete")
    solved = TASK in agg["resolved_ids"]
    tests = {}
    if patch:
        require(agg["completed_ids"] == [TASK], label)
        (report,) = (evaluation / "logs").rglob("report.json")
        require((report.parent / "patch.diff").read_bytes() == patch.encode(), f"{label} patch mismatch")
        result = read(report)[TASK]
        require(result["resolved"] == solved and result["patch_successfully_applied"], label)
        for field in ["FAIL_TO_PASS", "PASS_TO_PASS"]:
            outcomes = result["tests_status"][field]
            tests[field] = {k: len(outcomes[k]) for k in ["success", "failure"]}
        require(sum(tests["FAIL_TO_PASS"].values()) > 0, label)
    else:
        require(agg["empty_patch_ids"] == [TASK] and not solved, label)
    # Check delivered feedback after the runner's output truncation.
    observed = [(i, m["content"]) for i, m in enumerate(traj["messages"]) if m["role"] == "tool"]
    markers = {
        "scope": "[scope lines ",
        "diff": "[edit diff] tracked changes since the previous report",
        "syntax_rejection": "[edit rejected] New Python compile error",
    }
    feedback = {k: [i for i, text in observed if marker in text] for k, marker in markers.items()}
    evidence = dict(
        feedback_message_indices=feedback,
        seed=seed,
        arm=arm,
        exit_status=info["exit_status"],
        resolved=solved,
        tests=tests,
        patch_sha256=hashlib.sha256(patch.encode()).hexdigest(),
        empty_patch=not patch,
        api_calls=len(calls),
        peak_prompt_tokens=max(c["prompt"] for c in calls),
        peak_total_tokens=max(c["prompt"] + c["completion"] for c in calls),
    )
    return dict(
        run_id=run_id,
        task_id=TASK,
        condition=ARMS[arm],
        repeat_id=seed - 41,
        status="success" if solved else "failure",
        score=int(solved),
        evidence=evidence,
        latency_ms=traj["messages"][-1]["extra"]["elapsed_seconds"] * 1000,
        input_tokens=sum(c["prompt"] for c in calls),
        output_tokens=sum(c["completion"] for c in calls),
        cost_usd=float(sum(Decimal(str(c["amount"])) for c in calls)),
        missing_reasons={},
    )


def main():
    records = [json.loads(s) for s in (ROOT / "usage.jsonl").read_text().splitlines()]
    final = {r["rid"]: r for r in records}
    require(
        len(final) == len(records) // 2 and all(r["state"] == "ok" for r in final.values()),
        "review incomplete or failed requests",
    )
    run_id = "e03-openrouter-smoke-hseo1o2-20261224"
    labels = [f"{arm}/seed{seed}" for seed in range(42, 47) for arm in ARMS]
    require(set(labels) == {r["run"] for r in final.values()}, "unexpected runs")
    rows = [trial(k, [r for r in final.values() if r["run"] == k], run_id) for k in labels]
    require(sum(r["cost_usd"] for r in rows) <= 1, "cost cap")
    manifest = dict(
        run_id=run_id,
        execution_mode="real",
        task_ids=[TASK],
        repeats_per_condition={arm: 5 for arm in ARMS.values()},
        conditions={"baseline": "Base", "intervention": "SSS G+E"},
        seeds=list(range(42, 47)),
        model=MODEL,
        api="OpenRouter",
        budget_usd=1,
        wall_time_limit_seconds=600,
        sampling=dict(temperature=1, top_p=0.95, top_k=64),
        serving=read(ROOT / "provider.json"),
        scope="Alternative serving environment on one smoke task. Original QAT revision unverified.",
        scoring="SWE-bench resolved after submission or recovered patch. Agent stop reason recorded separately.",
        latency="Agent elapsed_seconds, excludes setup and grading.",
        source=read(HERE / "inputs.json")["origin"],
    )

    def save(name, obj):
        (HERE / name).write_text(json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False) + "\n")

    save("manifest.json", manifest)
    (HERE / "trials.jsonl").write_text("".join(json.dumps(t, allow_nan=False) + "\n" for t in rows))
    save("summary.json", summarize(HERE))


if __name__ == "__main__":
    main()
