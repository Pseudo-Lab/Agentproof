"""Run from the PR #10 E05 directory. Offline only. No API key needed."""
from contextlib import closing
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent
LIVE = ROOT / "live"
sys.path.insert(0, str(Path("../../harness").resolve()))
from summarize import summarize


def read(path):
    return json.loads(path.read_text())


def lines(path):
    return [json.loads(s) for s in path.read_text().splitlines()]


def write(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def offline():
    manifest = read(Path("data/w8_tasks_manifest.json"))
    alf = {t["case_id"]: t for t in manifest["alfworld_tasks"]}
    swe = {t["short_id"]: t for t in manifest["swebench_tasks"]}
    missing = {}
    unique = {}
    matrices = {}
    for path in sorted(Path("results/w8").iterdir()):
        result = summarize(path)
        assert result == read(path / "summary.json")
        write(ROOT / "offline" / (path.name + ".json"), result)
        rows = lines(path / "trials.jsonl")
        before = len(unique)
        for row in rows:
            e = row["evidence"]
            is_alf = e["benchmark"] == "ALFWorld"
            assert e["official_won" if is_alf else "official_passed"] == (row["status"] == "success")
            task = (alf if is_alf else swe).get(row["task_id"])
            if task is None:
                missing.setdefault(path.name, []).append(row["task_id"])
            else:
                if is_alf:
                    assert all(e[k] == task[k] for k in ("game_sha256", "action_limit", "goal"))
                else:
                    assert e["official_task"] == task["official_task_id"]
                    assert e["image"] == task["docker_image"]
                if row["condition"] == "intervention":
                    assert e["raw_memory_sha256"] == task["raw_memory_sha256"]
            normalized = row.copy()
            del normalized["run_id"]
            normalized["evidence"] = row["evidence"].copy()
            normalized["evidence"].pop("original_repeat_label", None)
            unique[json.dumps(normalized, sort_keys=True)] = row
        matrices[path.name] = dict(rows=len(rows), new_rows=len(unique)-before,
                                   cost_usd=round(sum(r["cost_usd"] for r in rows), 8))
    assert len(matrices) == 6
    # Recompute the original four-task comparison on exactly the W9 subset.
    ablation = Path("results/w8/alfworld-ablation-precheck-4tasks-r2")
    original = Path("results/w8/alfworld-11tasks-r2")
    manifest = read(original / "manifest.json")
    manifest["task_ids"] = read(ablation / "manifest.json")["task_ids"]
    selected = [t for t in lines(original / "trials.jsonl") if t["task_id"] in manifest["task_ids"]]
    with TemporaryDirectory() as tmp:
        path = Path(tmp)
        write(path / "manifest.json", manifest)
        (path / "trials.jsonl").write_text("".join(json.dumps(t) + "\n" for t in selected))
        matched = summarize(path)
        matched["run_id"] += "-matched-4"
        write(ROOT / "offline" / "matched-4.json", matched)
        assert matched["conditions"]["intervention"] == summarize(ablation)["conditions"]["intervention"]
    write(ROOT / "offline" / "costs.json", dict(
        missing_task_rows=missing, matrices=matrices, unique_rows=len(unique),
        normalized_cost_usd=round(sum(r["cost_usd"] for r in unique.values()), 8),
        main_cost_usd=round(sum(v["cost_usd"] for k, v in matrices.items()
                                if k in ("alfworld-11tasks-r2", "swebench-10tasks-r2")), 8)))


def replay(job, game, records, calls):
    from reproduce import start_env
    steps = re.findall(r"\[([a-z0-9-]+)\] step\s+(\d+)/\d+: (.+?) \| won=(True|False)",
                       (LIVE / (job + ".txt")).read_text())
    actions = iter(steps)
    usage = iter(calls)
    for rec in records:
        for key, label, kind in [
            ("baseline", "baseline", None),
            ("ablation_precheck", "ablation-precheck", "no_memory_precheck"),
            ("intervention_v2", "intervention-v2", "contrastive_memory_filter"),
        ]:
            stats = rec[key]
            events = []
            if kind:
                pre = next(usage)
                assert pre["kind"] == kind
                events.append(pre)
                if key == "intervention_v2":
                    assert json.loads(pre["note"])["use_memory"] == stats["use_memory"]
            with closing(start_env(game)) as env:
                state = env.reset()
                for n in range(1, stats["steps"] + 1):
                    arm, ix, action, won = next(actions)
                    event = next(usage)
                    assert event["kind"] == "tracked_action"
                    events.append(event)
                    assert arm == label and int(ix) == n and action in state.admissible_commands
                    state, _, done = env.step(action)
                    assert bool(state.won) == (won == "True")
                assert bool(state.won) == stats["won"]
                assert done or state.won or n == rec["action_limit"]
            stats["prompt_tokens"] = sum(e["prompt_tokens"] for e in events)
            stats["completion_tokens"] = sum(e["completion_tokens"] for e in events)
            stats["response_ids"] = [e["id"] for e in events]
            assert abs(sum(e["cost"] for e in events) - stats["cost_usd"]) < 1e-8
    assert next(actions, None) is None and next(usage, None) is None


def merge(records, cases, dest, baseline):
    dest.mkdir(exist_ok=True)
    run = "e05-w10-" + baseline + "-r5"
    manifest = dict(
        experiment_id="E05-memory-applicability", run_id=run, execution_mode="real",
        task_ids=list(cases), repeats_per_condition=dict(baseline=5, intervention=5),
        model="google/gemma-4-31b-it", provider="parasail/fp8", temperature=0,
        source_commit="130ff6caec82548687d06a3f366207ee095458f5",
        execution_order=["baseline", "ablation_precheck", "intervention_v2"],
        baseline_arm=baseline, action_limits=cases, budget_usd_all_jobs=10,
        cost_basis="OpenRouter usage.cost per response (USD), including pre-task calls",
        hashes=(ROOT / "source.sha256").read_text().splitlines(),
        config=read(Path("configs/w8_gated_memory.json")),
        time_basis="UTC of first and last successful response, including all three arms",
        first_response_utc=min(r["start"] for r in records),
        last_response_utc=max(r["end"] for r in records),
    )
    write(dest / "manifest.json", manifest)
    with (dest / "trials.jsonl").open("w") as fh:
        for rec in records:
            for condition, arm in (("baseline", baseline), ("intervention", "intervention_v2")):
                stat = rec[arm]
                evidence = dict(arm=arm, official_won=stat["won"], steps=stat["steps"],
                                action_limit=rec["action_limit"], source_job=rec["job"],
                                local_repeat=rec["local_repeat"], response_ids=stat["response_ids"])
                if arm == "intervention_v2":
                    evidence.update(use_memory=stat["use_memory"], raw_memory_sha256=rec["sha"])
                row = dict(run_id=run, task_id=rec["case"], repeat_id=rec["repeat"],
                           condition=condition, status="success" if stat["won"] else "failure",
                           score=int(stat["won"]), latency_ms=None,
                           missing_reasons={"latency_ms": "Not logged by the upstream runner"},
                           input_tokens=stat["prompt_tokens"], output_tokens=stat["completion_tokens"],
                           cost_usd=stat["cost_usd"], evidence=evidence)
                print(json.dumps(row), file=fh)
    write(dest / "summary.json", summarize(dest))


def verify_job(job, game, case, offset, repeats, sha):
    path = LIVE / ("w9-" + job)
    assert summarize(path) == read(path / "summary.json")
    rows = read(path / "repro_3way_summary.json")["records"]
    assert [(r["case"], r["repeat"]) for r in rows] == [(case, i+1) for i in range(repeats)]
    calls = lines(LIVE / (job + ".jsonl"))
    replay(job, game, rows, calls)
    for trial in lines(path / "trials.jsonl"):
        arm = "baseline" if trial["condition"] == "baseline" else "intervention_v2"
        stat = rows[trial["repeat_id"]-1][arm]
        assert (trial["status"] == "success") == stat["won"]
        assert trial["cost_usd"] == stat["cost_usd"]
        assert trial["input_tokens"] == stat["prompt_tokens"]
        assert trial["output_tokens"] == stat["completion_tokens"]
        if arm == "intervention_v2":
            assert trial["evidence"]["raw_memory_sha256"] == sha
    times = {e["id"]: e["utc"] for e in calls}
    for r in rows:
        r.update(job=job, sha=sha, local_repeat=r["repeat"], repeat=r["repeat"]+offset,
                 start=times[r["baseline"]["response_ids"][0]],
                 end=times[r["intervention_v2"]["response_ids"][-1]])
    return rows, calls


def unfinished(job, game, case, offset, limit, calls):
    """Independently verify observed steps in a batch that did not reach export."""
    from reproduce import start_env
    data = (LIVE / (job + ".txt")).read_text()
    blocks = data.split(">>> Case=")[1:]
    episodes = []
    cursor = 0
    for rep, block in enumerate(blocks, 1):
        for arm, kind in [("baseline",None), ("ablation-precheck","no_memory_precheck"),
                          ("intervention-v2","contrastive_memory_filter")]:
            actions = re.findall(r"\[" + arm + r"\] step\s+(\d+)/\d+: (.+?) \| won=(True|False)", block)
            start = cursor
            if kind and cursor < len(calls) and calls[cursor]["kind"] == kind:
                cursor += 1
            if not actions and cursor == start:
                break
            done = False
            with closing(start_env(game)) as env:
                state = env.reset()
                for n, (ix, action, won) in enumerate(actions, 1):
                    assert n == int(ix) and action in state.admissible_commands
                    assert calls[cursor]["kind"] == "tracked_action"
                    cursor += 1
                    state, _, done = env.step(action)
                    assert bool(state.won) == (won == "True")
                status = "success" if state.won else "failure" if done or len(actions) == limit else "interrupted"
            entries = calls[start:cursor]
            episodes.append(dict(job=job, task_id=case, repeat_id=rep+offset, arm=arm,
                                 status=status, steps=len(actions),
                                 response_ids=[e["id"] for e in entries],
                                 input_tokens=sum(e["prompt_tokens"] for e in entries),
                                 output_tokens=sum(e["completion_tokens"] for e in entries),
                                 cost_usd=round(sum(e["cost"] for e in entries),8)))
    assert cursor == len(calls)
    return episodes


def live(partial, include_interrupted):
    sys.path.insert(0, str(Path("src/w8_gated_memory").resolve()))
    from reproduce import DEFAULT_LIMITS, load_sample
    tasks = {t["case_id"]: t for t in read(Path("data/w8_tasks_manifest.json"))["alfworld_tasks"]}
    records = []
    incomplete = []
    events = lines(LIVE / "filter.jsonl")
    filter_cost = sum(e["cost"] for e in events)
    for case, limit in DEFAULT_LIMITS.items():
        spec, game = load_sample(case)
        task = tasks[case]
        assert task["game_sha256"] == spec["game"]["game_sha256"]
        assert task["action_limit"] == limit
        memory = json.dumps(spec["sources"]["semantic"]["memory"], ensure_ascii=False)
        sha = hashlib.sha256(memory.encode()).hexdigest()
        assert sha == task["raw_memory_sha256"]
        for job, offset, n in [(case, 0, 2), (case + "_r345", 2, 3)]:
            if not (LIVE / ("w9-" + job) / "summary.json").exists():
                if partial:
                    continue
                if include_interrupted:
                    calls = lines(LIVE / (job + ".jsonl"))
                    incomplete.extend(unfinished(job, game, case, offset, limit, calls))
                    events.extend(calls)
                    continue
            rows, calls = verify_job(job, game, case, offset, n, sha)
            print(job, "replayed", len(rows)*3, "episodes")
            records.extend(rows)
            events.extend(calls)
    if partial:
        return
    audit = {}
    names = ("baseline", "ablation_precheck", "intervention_v2")
    for r in records:
        audit[r["case"], r["repeat"]] = {key: "success" if r[key]["won"] else "failure" for key in names}
    for row in incomplete:
        key = row["task_id"], row["repeat_id"]
        arm = row["arm"].replace("-", "_")
        assert arm not in audit.setdefault(key, {})
        audit[key][arm] = row["status"]
    outcomes = []
    for case in DEFAULT_LIMITS:
        for rep in range(1, 6):
            statuses = audit.get((case, rep), {})
            outcomes.append(dict(case=case, repeat=rep, **{k: statuses.get(k,"not_started") for k in names}))
    triples = [r for r in outcomes if all(r[k] in ("success","failure") for k in names)]
    counts = {v: sum(r[k]==v for r in outcomes for k in names)
              for v in ("success","failure","interrupted","not_started")}
    assert sum(counts.values()) == 60
    write(ROOT / "coverage.json", dict(counts=counts, complete_triplets=len(triples),
          wins={k: sum(r[k]=="success" for r in triples) for k in names}, outcomes=outcomes))
    print(counts, "matched triplets", len(triples))
    for checkpoint in (LIVE / "interruptions").glob("*.txt"):
        job = checkpoint.stem.rsplit("-", 1)[0]
        prefix = [s for s in checkpoint.read_text().splitlines() if " | won=" in s]
        final = [s for s in (LIVE / (job + ".txt")).read_text().splitlines() if " | won=" in s]
        assert final[:len(prefix)] == prefix
    assert len(set(e["id"] for e in events)) == len(events)
    assert all(e["provider"] == "Parasail" and e["model"] == "google/gemma-4-31b-it" for e in events)
    complete = {c: limit for c, limit in DEFAULT_LIMITS.items()
                if sum(r["case"] == c for r in records) == 5}
    full = [r for r in records if r["case"] in complete]
    assert len(complete) == 4 or include_interrupted
    for name, run in (("matched-main", "alfworld-11tasks-r2"),
                      ("matched-precheck", "alfworld-ablation-precheck-4tasks-r2")):
        source = Path("results/w8") / run
        manifest = read(source / "manifest.json")
        manifest["task_ids"] = list(complete)
        selected = [t for t in lines(source / "trials.jsonl") if t["task_id"] in complete]
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            write(path / "manifest.json", manifest)
            (path / "trials.jsonl").write_text("".join(json.dumps(t) + "\n" for t in selected))
            matched = summarize(path)
            matched["run_id"] += "-matched"
            matched["subset"] = list(complete)
            write(ROOT / "offline" / (name + ".json"), matched)
    merge(full, complete, ROOT, "baseline")
    merge(full, complete, ROOT / "ablation", "ablation_precheck")
    if incomplete:
        write(ROOT / "partial_batches.json", incomplete)
    summary = {}
    for arm in ("baseline", "ablation_precheck", "intervention_v2"):
        stats = [r[arm] for r in full]
        summary[arm] = dict(wins=sum(s["won"] for s in stats), n=len(stats),
                            steps=sum(s["steps"] for s in stats),
                            cost_usd=round(sum(s["cost_usd"] for s in stats), 8))
    times = [datetime.fromisoformat(e["utc"]) for e in events]
    result = dict(complete_tasks=list(complete), arms=summary, responses=len(events), filter_check_usd=round(filter_cost, 8),
                  total_usd=round(sum(e["cost"] for e in events), 8),
                  input_tokens=sum(e["prompt_tokens"] for e in events),
                  output_tokens=sum(e["completion_tokens"] for e in events),
                  elapsed_seconds=(max(times)-min(times)).total_seconds(),
                  memory_used_in_complete_tasks=sum(r["intervention_v2"]["use_memory"] for r in full),
                  records=records)
    print(summary, result["total_usd"])
    write(ROOT / "verified.json", result)


if __name__ == "__main__":
    offline()
    if "--offline-only" not in sys.argv:
        live("--partial" in sys.argv, "--include-interrupted" in sys.argv)
