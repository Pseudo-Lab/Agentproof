# E05 — Memory Applicability Judgment & 선택적 기억 압축 (`Gated Memory Compression`)

> **W8/W9 교차 재현 빠른 시작:** W8 확장 본실험(**선택적 기억 압축**, ALFWorld + SWE-Bench Pro V2)의 전체 결과표와 분석은 [`CARD.md` 8절](CARD.md#8-w8-확장-본실험--선택적-기억-압축-gated-memory-compression-ablation--반복-신뢰성--비용-분석)에 있으며, 처음 실행하는 분을 위한 3단계 재현 명령은 아래 [W9 교차 재현 가이드](#w9-교차-재현-가이드-처음-실행하는-분도-바로-따라할-수-있는-3단계)에 정리되어 있습니다.

LLM 에이전트가 과거 경험(Memory)을 참고할 때, 현재 상황에 적절한 것은 활용하고 불필요한 것은 걸러낼 수 있는지 검증합니다. 1~7절은 오프라인 실패 진단 파일럿(BenchTrace), 8절은 온라인 실행 본실험(**선택적 기억 압축**, ALFWorld · SWE-Bench Pro V2)을 다룹니다.

## 요구 사항

- Python 3.10+ (표준 라이브러리만으로 공식 `harness/summarize.py` 검증 및 [`src/analyze.py`](src/analyze.py) 실행 가능)
- 실제 LLM API 재실행 시: OpenRouter API 키 (`.env`에 `OPENROUTER_API_KEY` 설정, 커밋 금지)

## 실행 및 검증 방법 (레포 루트에서 실행)

API 키나 외부 패키지 없이 저장된 파일럿 실행 로그 4종을 검증하고 [`CARD.md`](CARD.md)의 모든 수치를 즉시 재현할 수 있습니다.

```sh
# 1) AgentProof 공식 집계기(harness/summarize.py)로 4단계 파일럿 로그 검증
python3 harness/summarize.py experiments/E05-memory-applicability/results/pilot/pilot-initial-n100
python3 harness/summarize.py experiments/E05-memory-applicability/results/pilot/pilot-factorial-n100
python3 harness/summarize.py experiments/E05-memory-applicability/results/pilot/pilot-comparative-n159
python3 harness/summarize.py experiments/E05-memory-applicability/results/pilot/pilot-span-tradeoff-n159

# 2) CARD.md 3.1~3.4절의 전체 정확도 및 유익한/해로운 교정(Beneficial/Harmful Override) 표 재현
python3 experiments/E05-memory-applicability/src/analyze.py

# 3) 원자료로부터 새로운 run-id 폴더 재생성 점검 (기존 run-id는 덮어쓰지 않음)
python3 experiments/E05-memory-applicability/src/run.py --run-id verify-001 --stage span-tradeoff
python3 harness/summarize.py experiments/E05-memory-applicability/results/pilot/verify-001

# 4) W8 선택적 기억 압축(Gated Memory Compression) 6개 표준 로그 검증 (API 호출 없음)
python3 harness/summarize.py experiments/E05-memory-applicability/results/w8/alfworld-11tasks-r2
python3 harness/summarize.py experiments/E05-memory-applicability/results/w8/alfworld-pass3-5tasks-r3
python3 harness/summarize.py experiments/E05-memory-applicability/results/w8/alfworld-ablation-precheck-4tasks-r2
python3 harness/summarize.py experiments/E05-memory-applicability/results/w8/swebench-10tasks-r2
python3 harness/summarize.py experiments/E05-memory-applicability/results/w8/swebench-pass3-3tasks-r3
python3 harness/summarize.py experiments/E05-memory-applicability/results/w8/swebench-ablation-v1-3tasks-r2

# 5) W8 표(성공률, 반복 간 편차, pass^3, 토큰/금액, 성공 1건당 비용) 오프라인 재계산
python3 experiments/E05-memory-applicability/src/w8_gated_memory/analyze_w8.py
```

### W9 교차 재현 가이드 (처음 실행하는 분도 바로 따라할 수 있는 3단계)

이 레포에는 공식 ALFWorld Ablation 4과제 원본 게임(`.tw-pddl`)과 무수정 과거 기록(`data/w8_repro_samples/`), 그리고 외부 VM 없이 단독 실행되는 [`reproduce.py`](src/w8_gated_memory/reproduce.py)가 포함되어 있습니다.

#### 1단계: 무료 오프라인 로그 검증 (설치 0개 · API 키 불필요 · 1분)
위의 `harness/summarize.py` 6종과 `analyze_w8.py`를 실행해 `CARD.md` 8절 표와 숫자가 일치하는지 확인합니다.

#### 2단계: 실제 API로 핵심 알고리즘("선택적 기억 압축") 바로 확인 (설치 0개 · 약 `$0.0003` · 10초)
Windows / macOS / Linux 어디서나 Python 표준 라이브러리 + `OPENROUTER_API_KEY`만 있으면 바로 실행됩니다.

```sh
export OPENROUTER_API_KEY="<your-openrouter-key>"   # PowerShell: $env:OPENROUTER_API_KEY="<your-openrouter-key>"
python3 experiments/E05-memory-applicability/src/w8_gated_memory/reproduce.py \
  --mode filter --case cooling_holdout
```

- 과거 기억 없는 `Ablation (precheck)`과 과거 기억을 대조한 `Intervention (v2)`의 실제 LLM 출력을 나란히 출력합니다.
- **기대 결과 (재현 확인 기준):**
  - `Intervention (v2)`에서 `"use_memory": true`가 나오고, 과거 기록의 옛 물체·장소(`apple 1`, `diningtable 1`, `lettuce 2`)는 `"do_not_copy"`로 걸러지며, 냉각 절차만 `"applicable_procedure"`로 압축되면 정상입니다.

#### 3단계: 공식 ALFWorld 게임 끝까지 3자 대결 재현 (VM 불필요 · 약 `$0.005`/문제)
별도 QEMU VM 없이 공식 TextWorld 게임을 직접 실행해 **`baseline` vs `ablation(precheck)` vs `intervention(v2)`** 3자 비교를 돌리고, `harness/summarize.py` 표준 로그(`manifest.json`, `trials.jsonl`)와 3자 비교 요약(`repro_3way_summary.json`)을 자동 저장합니다.

- **Linux / macOS / WSL2(Ubuntu) 사용자:**
```sh
pip install alfworld
export OPENROUTER_API_KEY="<your-openrouter-key>"
# 1문제 빠른 재현 (cooling_holdout / two_objects / acquisition_heating / acquisition_cleaning / all 선택 가능)
python3 experiments/E05-memory-applicability/src/w8_gated_memory/reproduce.py \
  --mode full --case cooling_holdout --repeats 1 --run-id w9-repro-001

# 생성된 재현 로그를 AgentProof 공식 집계기로 검증
python3 harness/summarize.py experiments/E05-memory-applicability/results/repro/w9-repro-001
```

- **Windows 사용자 (Docker 1줄 실행 — `alfworld`는 Linux용 C 확장이 필요해 PowerShell 직접 `pip install` 대신 Docker/WSL2 권장):**
```powershell
$env:OPENROUTER_API_KEY="<your-openrouter-key>"
docker run --rm -e OPENROUTER_API_KEY -v "${PWD}:/work" -w /work python:3.11-slim bash -c `
  "apt-get update -qq && apt-get install -y -qq build-essential && pip install -q alfworld && python3 experiments/E05-memory-applicability/src/w8_gated_memory/reproduce.py --mode full --case cooling_holdout --repeats 1 --run-id w9-repro-001 && python3 harness/summarize.py experiments/E05-memory-applicability/results/repro/w9-repro-001"
```

- **기대 결과 (재현 확인 기준):**
  - `cooling_holdout` (12행동 한도) 기준 `baseline: FAIL (12)` · `ablation: FAIL (12)` · `intervention: PASS (약 8~10행동, use_mem=True)`가 나오면 재현 성공입니다. (`temperature=0`이어도 API 추론 변동성이 있으므로 `--repeats 2` 또는 `--case all`로 확인하시면 더 안정적입니다.)
  - 3자 비교 전체 결과는 `results/repro/<run-id>/repro_3way_summary.json`에 함께 저장됩니다. (`harness/summarize.py`는 표준 2조건 `baseline` vs `intervention`을 검증합니다.)
- *(참고: SWE-Bench Pro V2 전체 재현은 Docker 이미지가 필요하며, 모든 공식 과제 ID·Docker 이미지 태그·원본 기억 SHA-256은 [`data/w8_tasks_manifest.json`](data/w8_tasks_manifest.json)에 고정되어 있습니다.)*

## 폴더 구성

| 경로 | 설명 |
| --- | --- |
| [`CARD.md`](CARD.md) | 연구 질문(RQ1·RQ2), 실험 진행 과정(3.1~3.5절), 실제 로그 사례, 한계 및 후속 통제 실험 설계 |
| [`configs/baseline.json`](configs/baseline.json) | 기준선 설정 (보수적인 비교 적용성 검토 `D5`, `google/gemma-4-31b-it`, `temperature=0.0`, `seed=42`) |
| [`configs/intervention.json`](configs/intervention.json) | 개입 설정 (구간 구조를 강화한 비교 판단 `D6-G`, 동일한 모델·검색·디코딩 조건) |
| [`data/tasks.json`](data/tasks.json) | 평가 대상 태스크 289개(`pilot_n30`, `test_n100`, `eval_n159`)의 목표 구간, 정답 실패 라벨, 검색된 Memory 메타데이터 |
| [`data/split.json`](data/split.json) | Goal 단위 무누수 데이터 분할(`seed=42`, Memory Bank / Pilot / Test) 기록 |
| [`src/prompts.py`](src/prompts.py) | 7개 실패 분류 체계(Taxonomy) 및 비교 적용성 프롬프트 템플릿 |
| [`src/run.py`](src/run.py) | AgentProof 표준 포맷(`manifest.json`, `trials.jsonl`, `summary.json`) 생성 및 검증 실행기 |
| [`src/analyze.py`](src/analyze.py) | [`CARD.md`](CARD.md)에 보고된 단계별 정확도, 유익한 교정(`W→C`), 해로운 교정(`C→W`) 집계 스크립트 |
| [`results/pilot/`](results/pilot/) | AgentProof 표준 규격을 통과하는 4개 파일럿 단계별 실행 로그 (`manifest.json`, `trials.jsonl`, `summary.json`) |
| [`results/raw/`](results/raw/) | 각 조건의 세부 출력(`t_init`, `t_mem`, `supp_steps`, `cont_steps`, `decision`)이 보존된 전체 원자료 JSON/CSV |
| [`configs/w8_gated_memory.json`](configs/w8_gated_memory.json) | W8 선택적 기억 압축(`Gated Memory Compression`) 설정, v2/v1/precheck 프롬프트 전문, JSON 스키마 |
| [`data/w8_tasks_manifest.json`](data/w8_tasks_manifest.json) | W8/W9 재현용 ALFWorld 11과제·SWE-Bench Pro V2 10과제 공식 ID, Docker 이미지, 원본 기억 SHA-256 목록 |
| [`data/w8_repro_samples/`](data/w8_repro_samples/) | W9 단독 재현용 공식 ALFWorld 4과제 게임(`.tw-pddl`) 및 무수정 과거 기억 원본(`.json`) 묶음 |
| [`src/w8_gated_memory/`](src/w8_gated_memory/) | 선택적 기억 압축 모듈(`contrastive_filter.py`), 단독 W9 재현기(`reproduce.py`), 실행기, 오프라인 표 검증기(`analyze_w8.py`) |
| [`results/w8/`](results/w8/) | `harness/summarize.py` 통과 완료된 W8 표준 결과 로그 6종 (`alfworld-*`, `swebench-*`) |

## 알려진 차이·한계

- 본 실험의 평가 모델 호출은 OpenRouter(`google/gemma-4-31b-it`, `temperature=0.0`)를 통해 수행되었으며, 로컬 응답 캐시 구조상 개별 trial 단위의 응답 시간(`latency_ms`)과 토큰 사용량(`input_tokens`, `output_tokens`, `cost_usd`)은 `null` 및 `missing_reasons`로 명시하였습니다(전체 파일럿 누적 API 사용액 약 `$5.03`).
- [`CARD.md`](CARD.md) 5절에 기술된 Paired Memory Swap(`M+`/`M−` 쌍대 교체) 및 대칭적 근거 비교 실험은 API 한도 도달로 인해 본실험 계획으로만 사전 등록되어 있으며 아직 실행하지 않았습니다.
