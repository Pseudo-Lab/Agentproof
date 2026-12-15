"""Colab 결과 폴더(ZIP을 푼 것)를 AgentProof 공통 형식(manifest.json, trials.jsonl)으로 변환한다.

사용: python3 export_results.py <푼 결과 폴더> <출력 폴더> [--archive <원본 ZIP>]
원문 대화, 도구 인자·결과, 상태 스냅샷은 내보내지 않는다.
"""
import argparse
import hashlib
import json
from pathlib import Path

GENERAL = "Tool call failed."
CONDITION = {"general": "baseline", "specific": "intervention"}
HERE = Path(__file__).resolve().parent


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("source")
    parser.add_argument("output")
    parser.add_argument("--archive")
    parser.add_argument("--experiment-commit", default="f8496b9cb56124b103d4b1de3b1c14fde8ed119d")
    args = parser.parse_args()
    source, output = Path(args.source), Path(args.output)
    config = json.loads((source / "experiment_config.json").read_text())
    manifest = json.loads((source / "manifest.json").read_text())
    case_map = json.loads((HERE.parent / "data" / "original_case_map.json").read_text())["cases"]
    original = {(c["scenario"], c["category"]): c["original_case_id"] for c in case_map}
    records = {r["case_id"]: r for r in manifest["cases"]}
    candidates = {cid: json.loads((source / "candidates" / cid / "candidate.json").read_text()) for cid in records}
    for cid, cand in candidates.items():
        if (cand["scenario"], records[cid]["category"]) not in original:
            raise ValueError(f"원본 24개 케이스에 없는 케이스: {cand['scenario']} {records[cid]['category']}")
    seeds = config["seeds"]
    rows = []
    for path in sorted((source / "results" / "main").glob("*.json")):
        r = json.loads(path.read_text())
        if r["config_hash"] != digest(config) or r["manifest_hash"] != digest(manifest):
            raise ValueError(f"fingerprint mismatch: {path.name}")
        record, cand = records[r["case_id"]], candidates[r["case_id"]]
        feedback = r["messages"][cand["feedback_index"]]["content"]
        expected = GENERAL if r["feedback"] == "general" else record["specific_feedback"]
        status = "timeout" if r["stop_reason"] == "timeout" else ("success" if r["success"] == 1 else "failure")
        ev = r["evaluation"]
        rows.append({
            "run_id": output.name,
            "task_id": f"{r['model']}-{original[(cand['scenario'], record['category'])]}",
            "condition": CONDITION[r["feedback"]],
            "repeat_id": seeds.index(r["seed"]) + 1,
            "status": status,
            "score": r["success"],
            "latency_ms": r["latency_seconds"] * 1000,
            "input_tokens": int(r["prompt_tokens"]),
            "output_tokens": int(r["generated_tokens"]),
            "cost_usd": None,
            "missing_reasons": {"cost_usd": "무료 Colab T4 로컬 추론이라 API 과금이 없고, Colab 연산 비용은 계측되지 않는다."},
            "evidence": {
                "case_id": r["case_id"],
                "original_case_id": original[(cand["scenario"], record["category"])],
                "scenario": cand["scenario"],
                "model_label": r["model"],
                "seed": r["seed"],
                "category": record["category"],
                "scenario_family": record["cluster_id"],
                "initial_feedback_matches_config": feedback == expected,
                "initial_feedback_sha256": hashlib.sha256(feedback.encode()).hexdigest(),
                "native_grade_success": ev["success"],
                "milestone_similarity": ev["milestone_similarity"],
                "minefield_similarity": ev["minefield_similarity"],
                "final_check_scores": ev["final_checks"],
                "stop_reason": r["stop_reason"],
                "tool_calls": r["tool_calls"],
                "turns": r["turns"],
                "inference_seconds": r["inference_seconds"],
                "gpu": r["gpu"],
            },
        })
    rows.sort(key=lambda x: (x["task_id"], x["condition"], x["repeat_id"]))
    infra = sorted(p.name for p in (source / "infra_errors").glob("*.json")) if (source / "infra_errors").exists() else []
    sessions = sorted((source / "environment").glob("session_*.json")) if (source / "environment").exists() else []
    out_manifest = {
        "experiment_id": "E06-tool-feedback-recovery",
        "run_id": output.name,
        "execution_mode": "real",
        "reproduction_of": {"experiment_commit": args.experiment_commit, "original_run_id": "qwen3_4b_14b_controlled_v2"},
        "session_setup_ns": [int(p.stem.split("_")[1]) for p in sessions],
        "model": config["models"],
        "shared_config": config,
        "task_ids": sorted({r["task_id"] for r in rows}),
        "task_id_unit": "model label × 원본 ToolSandbox case ID (scenario·category 로 원본과 대응)",
        "unique_tool_sandbox_cases": len(records),
        "source_manifest_hash": digest(manifest),
        "source_config_hash": digest(config),
        "source_archive_sha256": hashlib.sha256(Path(args.archive).read_bytes()).hexdigest() if args.archive else None,
        "repeats_per_condition": {"baseline": len(seeds), "intervention": len(seeds)},
        "seed_policy": "seed " + ", ".join(map(str, seeds)) + " 가 repeat_id 1.." + str(len(seeds)) + " 에 대응",
        "execution_order": "4B then 14B; within each model, shuffle cases × feedback × seeds with Python random.Random(12011).",
        "cost_basis": "과금되는 모델 API 호출 없음. Colab 연산 비용은 미계측.",
        "latency_basis": "latency_seconds 의 복구 루프 벽시계 시간. 설치, 모델 로딩, 최종 채점 제외.",
        "token_basis": "trial 의 모든 모델 턴에 걸친 prompt·generated 토큰 합.",
        "publication_scope": "점수, 설정 지문, 지표만 공개. 원문 대화, 도구 인자·결과, 스냅샷, 환경 로그 제외.",
        "infrastructure_errors_in_export": len(infra),
        "infrastructure_error_files": infra,
    }
    output.mkdir(parents=True, exist_ok=True)
    (output / "manifest.json").write_text(json.dumps(out_manifest, ensure_ascii=False, indent=2) + "\n")
    (output / "trials.jsonl").write_text("".join(canonical(r) + "\n" for r in rows))
    print(json.dumps({"trials": len(rows), "tasks": len(out_manifest["task_ids"]), "feedback_ok": sum(r["evidence"]["initial_feedback_matches_config"] for r in rows), "infra_errors": len(infra)}))


if __name__ == "__main__":
    main()
