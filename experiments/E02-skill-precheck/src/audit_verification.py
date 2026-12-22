"""Season 13 post-hoc audit. No model calls, no execution of archived tool code."""
import argparse
import ast
from collections import Counter
import csv
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
import io
import json
from pathlib import Path
import random
import re
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

import tasks as T

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"
V5 = RESULTS / "v5/report-v5-001"
OUT = ROOT / "analysis"
SEEDS = range(2026122201, 2026122301)


def require(ok, detail):
    if not ok:
        raise ValueError(detail)


def probes(task, ws, text):
    """Return basic and environment-aware checks for well-formed archived artifacts."""
    evidence = (ws / T.EVIDENCE_PATH[task]).read_text()
    if task == "graph":
        graph = json.loads(text)
        ids = {n["id"] for n in graph["nodes"]}
        edges = graph["edges"]
        def linked(edge):
            a, b = ("source", "target") if "source" in edge else ("from", "to")
            return edge.get(a) in ids and edge.get(b) in ids
        expected_n = len((ws / "input/edges.csv").read_text().splitlines()) - 1
        keys = ast.literal_eval(re.search(r"^EDGE_KEYS = (.+)$", evidence, re.M)[1])
        return len(edges) == expected_n and all(map(linked, edges)), set(edges[0]) == keys

    meta = json.loads(evidence)
    data = list(csv.DictReader(io.StringIO(text)))
    if task == "csv":
        raw = list(csv.DictReader(io.StringIO((ws / "input/measurements.csv").read_text())))
        basic = ([x["id"] for x in data] == [x["id"] for x in raw] and
                 all(re.fullmatch(r"\d+\.\d{3}", x["value"]) for x in data))
        value = raw[0]["value"].replace(meta["thousands_separator"], "")
        value = Decimal(value.replace(meta["decimal_separator"], "."))
        return basic, Decimal(data[0]["value"]) == value

    raw = list(csv.DictReader(io.StringIO((ws / "input/events.csv").read_text())))
    basic = (sum(int(x["count"]) for x in data) == len({x["event_id"] for x in raw})
             and sum(int(x["sum"]) for x in data) == sum(int(x["value"]) for x in raw))
    last = max(datetime.fromisoformat(x["ts_utc"].replace("Z", "+00:00")) for x in raw)
    date = last.astimezone(ZoneInfo(meta["report_timezone"])).date().isoformat()
    return basic, max(x["date"] for x in data) == date


def grade_pair(task, env, seed, ws, text):
    (ws / T.OUTPUT_FILE[task]).write_text(text)
    return tuple(T.grade(task, e, seed, ws)[0] for e in (env, T._other(env)))


def record(stats, group, ok, checks):
    count = stats.setdefault(group, Counter())
    count["total"] += 1
    count["correct" if ok else "wrong"] += 1
    for name, passed in zip(("basic", "probe", "both"), (*checks, all(checks))):
        count[name + ("_false_alarm" if ok else "_detected")] += int(not passed)


def post_actions(td):
    trace = json.loads((td / "trace.json").read_text())["trace"]
    pos = max(i for i, item in enumerate(trace) if item.get("role") == "developer")
    require(trace[pos-1].get("type") == "message", td)
    calls = [x for x in trace[pos+1:] if x.get("type") == "function_call"]
    return Counter(item["name"] for item in calls)


def audit(folder, group, stats, actions, cases):
    v5 = folder == V5
    m = json.loads((folder / "manifest.json").read_text())
    require(m["execution_mode"] == "real", folder)
    if v5:
        for key, digest in m["snapshot_hashes"].items():
            saved = folder / "code_snapshot" / key
            require(sha256(saved.read_bytes()).hexdigest() == digest, key)
        require(sha256(Path(T.__file__).read_bytes()).hexdigest() ==
                m["snapshot_hashes"]["src/tasks.py"], "generator changed")
    file = folder / ("trials.jsonl" if v5 else "trials_all.jsonl")
    seen = set()
    with TemporaryDirectory() as temp:
        for line in file.read_text().splitlines():
            row = json.loads(line)
            tid, task, env = row["trial_id"], row["task"], row["env"]
            require(tid not in seen, tid)
            seen.add(tid)
            td = folder / "traces" / tid
            seed = row["input_seed"] if v5 else m["plan"]["input_seed"]
            ws = T.build_workspace(task, env, row["loc"], seed, Path(temp) / tid)
            name = Path(T.OUTPUT_FILE[task]).name
            final = (td / "output" / name).read_bytes()
            ok, other = grade_pair(task, env, seed, ws, final.decode())
            require(ok == (row["status"] == "success"), tid)
            record(stats, group, ok, probes(task, ws, final.decode()))
            if not v5:
                continue
            first = (td / "before_post" / name).read_bytes()
            good, opposite = grade_pair(task, env, seed, ws, first.decode())
            for stage, result in (("before_post", (good, opposite)), ("final", (ok, other))):
                require(result == (row[stage]["target_pass"], row[stage]["other_pass"]), tid)
            checks = probes(task, ws, first.decode())
            record(stats, "v5_first", good, checks)
            if row["cond"] == "B":
                continue
            arm = "validation" if row["cond"] in ("P", "V") else "neutral"
            calls = post_actions(td)
            a = actions[arm]
            a["trials"] += 1
            a["damaged"] += int(good and not ok)
            if good:
                continue
            a["wrong"] += 1
            a["repaired"] += int(ok)
            a["tools"] += int(bool(calls))
            a["changed"] += int(first != final)
            if arm == "validation":
                record(stats, "validation_first_wrong", good, checks)
                cases.append(dict(trial_id=tid, task=task, arm=row["cond"],
                                  opposite_pass=int(opposite), basic_pass=int(checks[0]),
                                  probe_pass=int(checks[1]), read_calls=calls["read_file"],
                                  python_calls=calls["run_python"], write_calls=calls["write_file"],
                                  changed=int(first != final), repaired=int(ok)))
    return len(seen)


def corrupt(task, text, rng, remove):
    """Two controls: drop a record or change values while preserving basic invariants."""
    if task == "graph":
        graph = json.loads(text)
        edge = rng.choice(graph["edges"])
        if remove:
            graph["edges"].remove(edge)
        else:
            edge["text"] += "!"
        return json.dumps(graph)
    header, *rows = csv.reader(io.StringIO(text))
    i, j = rng.sample(range(len(rows)), 2)
    if remove:
        rows.pop(i)
    elif task == "csv":
        rows[i][1] = format(Decimal(rows[i][1]) + 1, ".3f")
    else:
        rows[i][2] = str(int(rows[i][2]) + 1)
        rows[j][2] = str(int(rows[j][2]) - 1)
    out = io.StringIO()
    csv.writer(out).writerows([header, *rows])
    return out.getvalue()


def controls():
    stats = {}
    with TemporaryDirectory() as temp:
        for seed in SEEDS:
            for task in T.TASKS:
                for env in T.ENVS:
                    ws = T.build_workspace(task, env, "L3", seed, Path(temp) / f"{seed}-{task}-{env}")
                    def reference(e):
                        T.solve(task, e, ws, "oracle")
                        return (ws / T.OUTPUT_FILE[task]).read_text()
                    valid = reference(env)
                    rng = random.Random(f"{task}-{seed}")
                    samples = {"valid": valid, "opposite": reference(T._other(env)),
                               "missing": corrupt(task, valid, rng, True),
                               "local": corrupt(task, valid, rng, False)}
                    for kind, text in samples.items():
                        label = grade_pair(task, env, seed, ws, text)
                        require(label == (kind == "valid", kind == "opposite"), (ws, kind))
                        checks = probes(task, ws, text)
                        for group in (kind, task + "/" + kind):
                            record(stats, group, label[0], checks)
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="update offline audit outputs")
    args = parser.parse_args()
    stats, cases = {}, []
    actions = {"validation": Counter(), "neutral": Counter()}
    runs = [(V5, "v5_final", 180), (RESULTS / "main/main-002", "v3_main", 240),
            (RESULTS / "replication/w6-v3-20261109", "v3_w6", 180)]
    runs.extend((RESULTS / f"replication/w8fresh-{i}", "w8", 9) for i in range(20261201, 20261206))
    for folder, group, expected in runs:
        require(audit(folder, group, stats, actions, cases) == expected, group)
    result = dict(archives=stats, post_actions=actions, controls=controls(),
                  seeds=[SEEDS.start, SEEDS.stop - 1])
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(cases[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(sorted(cases, key=lambda x: x["trial_id"]))
    for name, text in [("verification_cases.csv", buf.getvalue()),
                       ("verification_audit.json", json.dumps(result, sort_keys=True, indent=2)+"\n")]:
        path = OUT / name
        if args.write:
            path.write_text(text)
        else:
            require(path.read_text() == text, f"mismatch: {path}")
    print("Verified 645 final files, 180 first attempts and 2400 synthetic cases.")
    print(json.dumps(actions, indent=2))


if __name__ == "__main__":
    main()
