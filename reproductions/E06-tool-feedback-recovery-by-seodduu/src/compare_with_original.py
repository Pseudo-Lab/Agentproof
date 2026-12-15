"""원본(PR #11) trials.jsonl 과 재현 trials.jsonl 을 모델·조건·오류 유형별로 비교한다.

사용: python3 compare_with_original.py <원본 run 폴더> <재현 run 폴더>
"""
import json
import sys
from collections import defaultdict
from pathlib import Path


def load(path):
    return [json.loads(line) for line in (Path(path) / "trials.jsonl").read_text().splitlines() if line.strip()]


def model(row):
    return row["evidence"]["model_label"]


def table(rows, key):
    out = defaultdict(lambda: [0, 0])
    for r in rows:
        out[key(r)][0] += r["score"]
        out[key(r)][1] += 1
    return out


def reliability(rows):
    by_task = defaultdict(list)
    for r in rows:
        by_task[(model(r), r["condition"], r["task_id"])].append(r["score"])
    out = defaultdict(lambda: [0, 0])
    for (m, c, _), scores in by_task.items():
        out[(m, c)][0] += int(all(scores))
        out[(m, c)][1] += 1
    return out


def fmt(pair):
    return f"{pair[0]}/{pair[1]} ({100 * pair[0] / pair[1]:.1f}%)" if pair[1] else "-"


def main():
    orig, repro = load(sys.argv[1]), load(sys.argv[2])
    first3 = [r for r in repro if r["repeat_id"] <= 3]
    extra = [r for r in repro if r["repeat_id"] > 3]
    result = {}
    print("## 모델 × 조건")
    print("| 모델 | 조건 | 원본 (seed 0~2) | 재현 seed 0~2 | 재현 seed 3~4 | 재현 전체 (seed 0~4) | 원본 반복 신뢰성 | 재현 반복 신뢰성 |")
    print("| --- | --- | --- | --- | --- | --- | --- | --- |")
    key = lambda r: (model(r), r["condition"])
    t = [table(x, key) for x in (orig, first3, extra, repro)]
    rel = [reliability(orig), reliability(repro)]
    for k in sorted(t[0]):
        print(f"| {k[0]} | {k[1]} | " + " | ".join(fmt(x[k]) for x in t) + f" | {fmt(rel[0][k])} | {fmt(rel[1][k])} |")
        result["/".join(k)] = {"original": t[0][k], "repro_seed0to2": t[1][k], "repro_seed3to4": t[2][k], "repro_all": t[3][k], "original_reliability": rel[0][k], "repro_reliability": rel[1][k]}
    print("\n## 모델 × 오류 유형 × 조건")
    print("| 모델 | 오류 유형 | 조건 | 원본 | 재현 seed 0~2 | 재현 전체 |")
    print("| --- | --- | --- | --- | --- | --- |")
    key = lambda r: (model(r), r["evidence"]["category"], r["condition"])
    t = [table(x, key) for x in (orig, first3, repro)]
    for k in sorted(t[0]):
        print(f"| {k[0]} | {k[1]} | {k[2]} | " + " | ".join(fmt(x[k]) for x in t) + " |")
    print("\n## 같은 seed(0~2) trial 단위 대조")
    index = {(r["task_id"], r["condition"], r["repeat_id"]): r for r in orig}
    same = defaultdict(int)
    diffs = []
    for r in first3:
        o = index[(r["task_id"], r["condition"], r["repeat_id"])]
        same["n"] += 1
        same["score"] += o["score"] == r["score"]
        same["input_tokens"] += o["input_tokens"] == r["input_tokens"]
        same["output_tokens"] += o["output_tokens"] == r["output_tokens"]
        same["feedback_hash"] += o["evidence"]["initial_feedback_sha256"] == r["evidence"]["initial_feedback_sha256"]
        same["all"] += all(o[f] == r[f] for f in ("score", "input_tokens", "output_tokens")) and o["evidence"]["tool_calls"] == r["evidence"]["tool_calls"] and o["evidence"]["turns"] == r["evidence"]["turns"]
        if o["score"] != r["score"]:
            diffs.append([r["task_id"], r["condition"], r["repeat_id"], o["score"], r["score"]])
    print(json.dumps(dict(same)))
    print("점수가 다른 trial:", json.dumps(diffs))
    print("\n## 지표")
    for name, rows in (("원본", orig), ("재현", repro)):
        for cond in ("baseline", "intervention"):
            sel = [r for r in rows if r["condition"] == cond]
            print(name, cond, f"평균 복구 시간 {sum(r['latency_ms'] for r in sel) / len(sel) / 1000:.2f}초, 입력 토큰 {sum(r['input_tokens'] for r in sel)}, 출력 토큰 {sum(r['output_tokens'] for r in sel)}, trial당 입력 {sum(r['input_tokens'] for r in sel) / len(sel):.0f} 출력 {sum(r['output_tokens'] for r in sel) / len(sel):.1f}")
    stops = defaultdict(int)
    for r in repro:
        stops[r["evidence"]["stop_reason"]] += 1
    print("재현 종료 사유:", dict(stops))


if __name__ == "__main__":
    main()
