# E03 — SSS G+E QAT 재현

공식 SWE-bench 환경에서 Base, SSS G+E, CodeStruct, SWE-agent 인터페이스를 같은 mini-swe-agent 실행기로 비교합니다. G+E는 기존 셸 명령 결과에 검색 문맥과 편집 피드백을 붙입니다. [실험 카드](../CARD.md) · [업스트림 버전](../configs/upstreams.lock.json)

## 설치 및 스모크

Linux x86-64에서 Docker와 `uv`를 준비하고 저장소 루트에서 실행합니다.

```bash
cd experiments/E03-aci-sue/reproduction
git clone https://github.com/SWE-bench/SWE-bench.git external/SWE-bench
git -C external/SWE-bench checkout --detach 726c5461e2ef52d83cf1ea2107870a8bb3328d57
uv sync --locked --managed-python --python 3.12.11 --extra research
.venv/bin/python scripts/run_experiment.py configs/reproduction/smoke.json --prepare-only
```

스모크는 모델 없이 공식 SWE-bench 이미지 한 개를 띄워 도구 설치를 확인합니다.

## 모델 서버

기본 주소는 `http://127.0.0.1:8000/v1`입니다. 기존 OpenAI 호환 서버 주소는 `api_base`에 지정합니다. [공통 설정](configs/reproduction/common.json)

할당된 GPU가 보이는 셸에서 논문 모델을 띄울 수 있습니다. [서버 설정](src/minisweagent/config/extra/serve-gemma31b-qat.yaml)

```bash
uv sync --locked --project environments/serve
environments/serve/.venv/bin/vllm serve google/gemma-4-31B-it-qat-w4a16-ct \
  --config src/minisweagent/config/extra/serve-gemma31b-qat.yaml --port 8000
```

## 실험 실행

인증 없는 로컬 서버에서 한 문제를 실행합니다. `--resume`은 준비한 폴더를 이어서 사용합니다.

```bash
curl -fsS http://127.0.0.1:8000/v1/models
OPENAI_API_KEY=EMPTY .venv/bin/python scripts/run_experiment.py configs/reproduction/smoke.json --resume
```

본실험은 `verified100`에서 Base, SSS G+E, CodeStruct, SWE-agent를 시드 42·43·44로 실행합니다. 시스템 프롬프트 토큰도 집계하려면 먼저 토크나이저를 받습니다.

```bash
.venv/bin/hf download google/gemma-4-31B-it-qat-w4a16-ct tokenizer.json \
  --revision 52f3f65bc7a02d555763bc923bd1d9094898219d \
  --local-dir models/gemma-4-31B-it-qat-w4a16-ct
```

```bash
OPENAI_API_KEY=EMPTY .venv/bin/python scripts/run_experiment.py configs/reproduction/main.json
```

`verified100`은 당시 이전 작업에 노출된 문제를 제외한 364개 후보에서 시드 20261031로 비복원 균등 추출한 100문제입니다. 이후 개발에도 사용했습니다. 공개 설정은 공식 SWE-bench 이미지를 쓰며, 논문 당시 이미지와 입력을 보유한 환경에서는 `verified100_local`을 사용할 수 있습니다. [선택 기록](src/minisweagent/config/datasets/swe-verified-heldout100-20261031.json)

자체 실험은 JSON에서 `data`, `configs`, `overrides`, `output`을 지정합니다. 반복 설정은 `runs`에 둡니다. [설정 예시](configs/reproduction/main.json)

## 평가

공식 채점과 집계는 자동으로 이어집니다. 결과는 `results/reproduction/metrics/`의 `results.json`과 `metrics.csv`에 저장됩니다. 성공률은 회차별 평균 ± 표본 표준편차로 보고합니다. 직접 제출과 자동 제출 포함 기준을 각각 집계합니다.

```bash
.venv/bin/python scripts/qat_sev_report.py --status results/reproduction/sss/seed42
.venv/bin/python scripts/qat_sev_report.py \
  --success-config configs/reproduction/main.json \
  --output results/reproduction/metrics-recomputed
```

```bash
.venv/bin/python -m pytest -q tests/aci/test_run_experiment.py \
  tests/aci/test_repeated_success.py tests/aci/test_search_grep.py tests/aci/test_syntax_guard.py
```
