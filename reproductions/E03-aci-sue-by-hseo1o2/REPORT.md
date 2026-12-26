# E03 aci-sue 교차 재현 — hseo1o2

| 항목 | 내용 |
| --- | --- |
| 원 실험자 / 재현자 | muuty / hseo1o2 |
| 원본 | [PR #14](https://github.com/Pseudo-Lab/Agentproof/pull/14) · [QAT 재현 패키지](https://github.com/Pseudo-Lab/Agentproof/tree/1296c33d57979fedc086b67aa5dbbc89a2da5dbe/experiments/E03-aci-sue/reproduction) · `1296c33d57979fedc086b67aa5dbbc89a2da5dbe` |
| 재현 코드 | 도구 및 채점 대조 `72a24178de058e6dc8f47930c700645fa7685b53` · OpenRouter 실행 및 집계 `6968a33556d16f6ecd9adfc5ebe2439bd447fa30` |
| 실행일 | 2026-12-22 ~ 2026-12-24 |
| 결론 | **일부 재현** · 입력 준비, 도구 동작과 공식 채점 경로 확인. 원본 QAT 서버를 확보하지 못해 OpenRouter 조건을 별도로 측정했다. |

## 요약

공개 패키지의 네 인터페이스와 세 시드에서 동일한 SWE-bench Verified 100문제를 준비했다. 공식 이미지에서 동일한 검색과 편집을 반복하자 SSS G+E는 5회 모두 함수 문맥과 변경 내역을 보여줬고, Base는 5회 모두 검색 일치 행만 보여줬다. 열 번의 실행에서 만들어진 패치는 동일했다. 이 도구 점검과 별개로 OpenRouter에서 같은 문제를 두 조건으로 풀고 공식 테스트로 채점했다. **Base와 SSS G+E 모두 5회 중 5회 통과했다.** SSS의 누적 비용은 27.0% 낮았으나 시드 42를 제외하면 차이의 방향이 바뀌었다.

## 1. 재현 범위

[원본 README](https://github.com/Pseudo-Lab/Agentproof/blob/1296c33d57979fedc086b67aa5dbbc89a2da5dbe/experiments/E03-aci-sue/reproduction/README.md)의 QAT 실행 경로를 선택했다. 원본 커밋에는 비교할 QAT 추론 기록과 공식 채점 집계가 없었다. CARD의 과거 Lite 5문제는 모델 설정·과제·도구가 달라 비교에서 제외했다.

- 전체 입력 준비와 README의 Docker 설치 점검, 테스트 네 파일을 실행했다.
- 도구 동작 점검은 원본 `smoke.json`이 지정하고 고정 100개에도 포함된 `pytest-dev__pytest-5262` 한 문제로 제한했다. 이슈의 정답 패치를 사용하지 않았다.
- 대조 패치와 실제 모델의 패치에 각각 공식 채점기를 적용했다. [모델 실행 기록](trials.jsonl)과 [집계](summary.json)에는 OpenRouter 추가 실험만 포함한다.

## 2. 방법

### 2.1 환경과 차이

호스트는 macOS 26.5 arm64, 메모리 24 GiB다. Docker Engine 29.6.2에서 Linux amd64 이미지를 에뮬레이션했다. CPython 3.12.11과 uv 0.11.19를 사용했다. SWE-bench와 데이터셋 revision, 원본 설정과 입력 파일의 해시는 [inputs.json](inputs.json)에 있다. [도구 로그](tool_checks.jsonl)에 실제 Docker 이미지 ID와 작업 대상의 base commit을 남겼다.

원본 모델은 `google/gemma-4-31B-it-qat-w4a16-ct` revision `52f3f65bc7a02d555763bc923bd1d9094898219d`다. 이 Mac에서 원본 vLLM용 NVIDIA GPU와 실행 중인 로컬 모델 서버를 확보하지 못했다. 이 모델로 실행한 추론은 0회다. 아래 OpenRouter 결과는 같은 모델 계열의 다른 서빙 조건에서 얻었다.

### 2.2 실행 조건

`main.json --prepare-only`로 Base, SSS G+E, CodeStruct, SWE-agent × 시드 42·43·44를 준비했다. 이 명령은 1,200회 추론이나 Docker 기동을 수행하지 않는다. 각 설정에서 중복 없는 ID 100개, 공개 필드, 지정 시드 및 전체 입력 파일의 동일성을 검사했다.

[probe.py](probe.py)는 준비된 Base와 SSS의 seed42 설정을 읽어 원본 환경 생성기를 호출한다. 예비 점검 한 쌍 이후 새 컨테이너를 매회 열고, 두 조건의 실행 순서를 매 쌍 뒤집었다. 깨끗한 작업 트리에서 같은 `grep`으로 `_prepareconfig` 호출을 검색하고 같은 `sed`로 함수 앞에 주석 한 줄을 삽입했다. 검색 응답에 함수 정의가 있는지, 편집 응답에 추가한 줄이 보이는지, 두 조건의 실제 diff가 같은지 확인했다. 원본 SSS 설정에서 `ACI_EDIT_TESTS=0`이므로 편집 피드백은 diff 표시만을 뜻한다.

### 2.3 실행 명령

저장한 열 건은 아래 한 줄로 검증할 수 있다. Python 표준 라이브러리만 사용한다.

```bash
python3 reproductions/E03-aci-sue-by-hseo1o2/verify.py
```

다시 실행하려면 이 폴더가 있는 저장소 루트에서 시작한다. 아래는 새 작업 트리 기준이다. 실제 실행에서는 전체 clone이 느려 고정 커밋만 가져왔고, 동일 revision의 로컬 Hugging Face 캐시와 공식 Docker 이미지를 사용했다. 캐시가 없으면 최초 데이터 다운로드 시 오프라인 환경 변수 두 개를 해제한다.

```bash
CHECKS="$PWD/reproductions/E03-aci-sue-by-hseo1o2"
git fetch origin refs/pull/14/head
git worktree add --detach ../e03-qat 1296c33d57979fedc086b67aa5dbbc89a2da5dbe
cd ../e03-qat/experiments/E03-aci-sue/reproduction
git init -q external/SWE-bench
git -C external/SWE-bench fetch --depth=1 --no-tags https://github.com/SWE-bench/SWE-bench.git 726c5461e2ef52d83cf1ea2107870a8bb3328d57
git -C external/SWE-bench checkout --detach FETCH_HEAD
uv sync --locked --managed-python --python 3.12.11 --extra research
export DOCKER_DEFAULT_PLATFORM=linux/amd64 LITELLM_LOCAL_MODEL_COST_MAP=True
export PYTHONPATH="$PWD/src:$PWD/external/SWE-bench"
export HF_HUB_OFFLINE=1 HF_DATASETS_OFFLINE=1
.venv/bin/python scripts/run_experiment.py configs/reproduction/main.json --prepare-only
# 원본 smoke는 macOS 호스트에서 실행 파일 형식 오류로 중단됐다.
.venv/bin/python scripts/run_experiment.py configs/reproduction/smoke.json --prepare-only
```

Mac에서 이어서 실행한 보완 절차다. 두 실행 파일의 마운트 원본을 Linux용으로 변경했다. 스모크 출력 경로와 컨테이너 정리용 라벨도 분리했다. 원본 저장소의 추적 파일은 수정하지 않았다.

```bash
uv python install --no-bin --install-dir "$PWD/.local-runtime" cpython-3.12.11-linux-x86_64-gnu
uv pip install --python-version 3.12 --python-platform x86_64-manylinux_2_17 \
  --target .local-runtime/uv-linux uv==0.11.19
.venv/bin/python "$CHECKS/smoke_linux.py"
bash "$CHECKS/linux_tests.sh"
.venv/bin/python "$CHECKS/probe.py" .local-runtime/recheck.jsonl
python3 "$CHECKS/verify.py" .local-runtime/recheck.jsonl
```

### 2.4 비용과 계산 자원

도구·채점 대조 실험은 유료 모델 API를 호출하지 않았다. Colab 환경 점검 전후의 계정 표시 잔액은 99.99단위와 99.83단위였다. 차이는 0.16단위이며 개별 시도별 청구액은 확인하지 않았다. 종료 시 활성 세션은 0개였다. CPU에서 실행한 본 점검 열 건은 컨테이너 생성부터 정리까지 합계 87.888초였다. Base 16.540초, SSS 71.348초로 컨테이너별 의존성 설치와 에뮬레이션이 포함된다. 모델 지연시간이나 효율을 비교할 수 없다.

## 3. 결과

### 3.1 원본과 비교

| 점검 항목 | 원본 PR #14 | 이번 실행 |
| --- | --- | --- |
| README 테스트 | 통과 69, 건너뜀 18 | Linux에서 통과 69, 건너뜀 18 |
| 공식 Docker 스모크 | 통과 | Mac에서 실행 파일 오류, Linux 바이너리 연결 후 통과 |
| 본실험 입력 준비 | 설정별 100개 | 12개 설정 모두 100개, 동일 SHA-256 |
| 원본 QAT의 Base 및 SSS 문제 해결률·반복 신뢰성 | 공개 집계 없음 | 두 조건 모두 추론 0회, 산출 불가 |

[검사 출력 발췌](checks.txt)에는 실패한 호스트 검사도 포함했다. Mac에서는 34개 통과, 40개 실패, 18개 건너뜀으로 경로 표기와 셸 출력 차이 등이 관찰됐다. Linux에서 건너뛴 18개는 별도 컨테이너에 원본 도구의 `flake8==7.1.1`을 설치해 모두 통과했다.

### 3.2 추가 도구 점검

| 조건 | 함수 문맥 표시 | 편집 diff 표시 | 의도한 패치 생성 |
| --- | ---: | ---: | ---: |
| Base | 0/5 | 0/5 | 5/5 |
| SSS G+E | 5/5 | 5/5 | 5/5 |

일치 행은 두 조건 모두 60행이었다. SSS는 48행의 함수 정의와 주변 코드도 반환했다. [원시 출력](tool_checks.jsonl)에서 동일한 패치 해시와 다른 응답을 확인할 수 있다.

### 3.3 공식 채점기 대조 실험

고정 100문제와 로컬 공식 이미지의 교집합에서 smoke 문제가 속한 pytest 3개 전부와 ID 순으로 앞선 Django 2개를 골랐다. 각 문제에 ① 문제와 무관한 파일 하나를 추가하는 패치와 ② 데이터셋의 정답 패치를 적용했다. 원본 `runner.grade`와 고정 SWE-bench 커밋을 사용했고, 동시 작업 수 2개와 문제당 600초의 **채점** 한도를 지정했다. 열 패치 모두 정상 적용됐으며 실행 오류와 미완료는 없었다.

| 대조 입력 | 해결 판정 | FAIL_TO_PASS 테스트 통과 |
| --- | ---: | ---: |
| 무관한 파일 추가 | 0/5 | 0/10 |
| 정답 패치 | 5/5 | 10/10 |

[과제별 검사 결과](grading_checks.json)는 채점 경로가 두 대조 입력을 구분했음을 보여준다. 에이전트의 해결률로 해석할 수 없다. 정답과 채점용 테스트는 채점 폴더에만 두고 재현 제출물에서 제외했다. 위와 같은 원본 작업 폴더에서 다음 명령으로 확인한다.

```bash
.venv/bin/python "$CHECKS/check_grader.py" results/grader-controls
python3 "$CHECKS/verify_grades.py" results/grader-controls > results/observed-controls.json
diff -u "$CHECKS/grading_checks.json" results/observed-controls.json
```

### 3.4 모델 실행 준비

[준비 스크립트](prepare_pairs.py)로 원본 smoke 문제 한 개의 Base와 SSS 설정을 각 5개씩 생성하고 대조했다. 원본 시드 42·43·44와 추가 시드 45·46을 사용하며 쌍마다 조건 순서를 교대한다. 모델 ID, 시드, 추론 시간 한도 600초, 과제 ID 및 아직 추론 결과가 없음을 검사했다. 시드 추가와 작업자 1명으로의 축소는 원본 본실험과 다른 점이다. 아래 명령은 실행 계획을 생성하고 각 조건의 Docker 환경을 검사한다. 모델을 호출하지 않는다.

```bash
.venv/bin/python "$CHECKS/prepare_pairs.py"
.venv/bin/python "$CHECKS/check_pairs.py"
diff -u "$CHECKS/pair_checks.json" .local-runtime/pair-checks.json
```

[실행 전 대조 결과](pair_checks.json)에서 10건 모두 원본 100문제 중 동일한 공개 입력과 일치했다. 각 설정에서 새 Docker 컨테이너를 시작해 시작 커밋과 작업 트리가 깨끗한지 확인했다. SSS에서는 편집 훅 파일과 도구용 Python 실행 권한도 검사했다. 10건 모두 통과했다. 이는 채점이나 모델 반복 횟수에 포함하지 않았다.

설정 비교는 준비된 `agent.yaml` 전체에서 실행별 감사 로그 경로와 컨테이너 라벨을 제외했다. 읽기 전용 마운트는 호스트 경로가 다르므로 컨테이너 안의 목적지와 읽기 전용 여부를 대조했다. 중첩이나 중복이 없는 목적지만 정렬했다. 시드 42~44는 같은 시드의 원본과 대조했고 45·46은 원본 44에서 시드만 변경한 설정과 대조했다.

### 3.5 Colab 추론 환경

원본 서버 설정과 `environments/serve`의 프로젝트 파일, 잠금 파일을 고정 커밋에서 받아 [SHA-256](inputs.json)을 대조했다. A100을 요청했으나 Colab이 T4를 배정했다. G4는 최초 대기를 중단한 후 다른 세션 없이 다시 요청했다. 15분이 지나도 배정되지 않아 대기를 종료했다. T4에서 Python 3.12.11로 `uv sync --locked`가 완료됐다. 원본 잠금 파일은 vLLM 0.32.0을 지정한다.

L4도 별도로 요청했으나 Colab이 T4를 배정했다. `nvidia-smi`에서 Tesla T4 15,360 MiB와 드라이버 580.82.07을 확인했다. 시스템 RAM은 12.67 GiB였다. L4용 옵션은 실행되지 않았다. T4에서 진행한 세 번의 기동 시험은 예비 실험으로 분류했다. 원본 서버 설정에 GPU 기종은 명시되지 않았다.

T4에서는 원본 가중치의 모델 ID와 revision, 문맥 길이 32,768, 도구 호출·추론 파서를 설정에 그대로 두었다. 아래 공통 옵션으로 FP16 연산, 텍스트 전용 처리와 CPU 오프로딩을 지정했다. 이 변경은 수치 결과와 토큰 처리 속도에 영향을 줄 수 있다. 같은 600초 안에 시도할 수 있는 도구 호출 횟수도 달라질 수 있다.

GPU 런타임의 임시 폴더에 `uv.lock`, `pyproject.toml`, `serve-gemma31b-qat.yaml`을 내려받고 해시를 확인한 후 아래와 같은 명령을 사용한다. 예시는 두 번째 시도의 설정이다. Colab에서는 Python에서 임시 인증값을 만들어 서버 자식 프로세스에만 전달하고, 서버가 종료되거나 준비될 때까지 상태를 확인했다. 아래 명령은 로컬 루프백에만 바인딩하며 외부 터널을 열지 않는다.

```bash
uv sync --locked --managed-python --python 3.12.11
.venv/bin/python -c 'import torch, vllm; print(vllm.__version__, torch.__version__, torch.version.cuda, torch.cuda.get_device_name(), torch.zeros(1, device="cuda").item())'
OFFLOAD_GIB=6.5
VLLM_API_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')" \
  .venv/bin/vllm serve google/gemma-4-31B-it-qat-w4a16-ct \
  --config serve-gemma31b-qat.yaml --port 8000 --cpu-offload-gb "$OFFLOAD_GIB" \
  --enforce-eager --max-num-seqs 1 --gpu-memory-utilization 0.95 \
  --dtype half --language-model-only --max-num-batched-tokens 512
```

Python에서 실제 CUDA 텐서를 생성해 0을 읽었다. [기동 로그 발췌](checks.txt)에 vLLM 0.32.0, torch 2.13.0+cu130과 메모리 진단을 남겼다.

| CPU 오프로딩 한도 (`--cpu-offload-gb`) | 관측 | 판정 |
| --- | --- | --- |
| 8 GiB | 가중치 초기화 도중 엔진 종료. 종료 후 호스트의 누적 `oom_kill`은 3, 시작 전 수치는 미측정 | 원인 미확정 |
| 6.5 GiB | GPU 여유 2.37 GiB에서 2.62 GiB 할당 실패. 호스트 `oom_kill`은 3으로 유지 | CUDA 메모리 부족 |
| 7.25 GiB | 엔진 초기화 실패. 같은 구간의 호스트 `oom_kill`이 3에서 6으로 증가 | 호스트 메모리 부족에 따른 프로세스 종료 관측 |

`oom_kill`은 시스템 전체의 누적 값이다. 증가량만으로 개별 프로세스의 신원은 확인할 수 없다. 이 세 번의 기동 실패로 T4의 모든 구성이 불가능하다고 일반화할 수 없다. 서버가 준비되기 전에 종료됐으므로 600초 추론 한도 초과나 오답으로 집계하지 않았다. 이 Colab 점검에서는 추론용 터널을 개설하지 않았고 문제나 모델 응답을 전송하지 않았다. 이후 A100과 G4를 총 39회 요청했으나 할당 대기 종료가 22회, 다른 기종 배정이 17회였다. 재시도는 중지했다.

### 3.6 OpenRouter에서 수행한 추가 실험

원본 smoke 과제 `pytest-dev__pytest-5262`를 고정했다. [설정](manifest.json)에서 Base와 SSS G+E에 각각 시드 42~46을 요청했다. 같은 시드의 두 조건은 별도 컨테이너에서 동시에 시작했다. 시드 쌍은 순서대로 실행했다. 서버가 시드를 완전히 재현한다는 보장은 없다. 이전 파일럿 결과나 대조 패치를 입력으로 사용하지 않았다.

- OpenRouter의 `google/gemma-4-31b-it`을 CoreWeave FP4로 고정하고 다른 제공업체로의 전환을 껐다. 원본의 QAT W4A16 가중치, vLLM 버전, GPU 및 파서 일치는 확인할 수 없다.
- 온도 1, top-p 0.95, top-k 64와 실행당 600초 한도를 유지했다. 서버의 사고 모드는 OpenRouter의 `reasoning.enabled`로 요청했다. 에이전트의 문맥 설정은 32,768이지만 제공업체의 문맥 창은 262,144다. 요청당 출력 상한 32,768은 입력과 출력을 합친 원본 서버 한도와 다르다.
- 재현자가 승인한 총비용 상한은 1달러다. 원 실험자와의 사전 비용 합의는 확인되지 않았다. 각 요청 전 최대 단가와 토큰 한도를 기준으로 0.04달러를 확보하고 응답의 `usage.cost`로 정산했다. 실행기 내부의 비용 필드는 0으로 기록돼 사용하지 않았다.
- 첫 채점 시 하위 프로세스가 SWE-bench를 찾지 못했다. 고정 체크아웃을 Python 경로에 지정하고 같은 패치를 채점했다. 앞선 쌍의 채점과 다음 쌍의 추론이 일부 겹쳐 경과 시간에는 호스트 경합이 포함될 수 있다.

**공식 채점**

| 조건 | 직접 제출 | 해결 | 5회 모두 성공한 과제 | 오류 및 시간 초과 |
| --- | ---: | ---: | ---: | ---: |
| Base | 5/5 | 5/5 | 1/1 | 0 |
| SSS G+E | 5/5 | 5/5 | 1/1 | 0 |

열 건 모두 제출 패치와 채점기에 전달한 패치의 바이트가 일치했다. 각 실행에서 문제 재현 테스트 1개와 기존 테스트 108개를 통과했다. AgentProof 집계와 원본 E03 반복 평가 집계가 일치했다. 이 문제에서는 두 조건 모두 만점이므로 해결률 차이로 개입 효과를 식별하기 어렵다.

**호출과 비용**

| 시드 | Base 호출 | SSS 호출 | Base 비용($) | SSS 비용($) | Base 시간(초) | SSS 시간(초) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 42 | 41 | 12 | 0.05193 | 0.01023 | 155 | 76 |
| 43 | 23 | 15 | 0.02431 | 0.01125 | 108 | 76 |
| 44 | 13 | 28 | 0.00977 | 0.03819 | 47 | 168 |
| 45 | 22 | 21 | 0.02016 | 0.02254 | 78 | 114 |
| 46 | 28 | 22 | 0.03017 | 0.01731 | 92 | 99 |
| 합계 | 127 | 98 | 0.13634 | 0.09953 | 480 | 533 |

비용 합계는 반올림 전 225개 응답을 기준으로 0.23586250달러다. 실행 전후 OpenRouter 키의 잔여 한도 차이도 소수점 이하 여덟 자리까지 일치했다. Base의 누적 입력과 출력은 1,253,527토큰과 32,305토큰, SSS는 899,857토큰과 28,060토큰이었다. 단일 호출의 입력과 출력 합계는 최대 18,498토큰이었다. 시간은 컨테이너 준비와 채점을 제외한 에이전트 경과 시간의 합이다. 동시에 실행한 두 조건의 시간을 더하면 실제 대기 시간보다 길다.

SSS는 5쌍 중 4쌍에서 호출 수가 적고 3쌍에서 비용이 낮았다. 전체 호출 수는 22.8%, 비용은 27.0% 적었지만 실행 시간 합계는 11.0% 길었다. **시드 42 하나의 차이가 합계에 미치는 영향이 크다.** 사후 민감도 점검으로 42를 빼면 나머지 네 쌍의 호출 수는 양쪽 모두 86회이고 비용은 SSS가 5.8% 더 높다. 본 집계에는 다섯 쌍을 모두 유지했다.

**모델에 전달된 도구 피드백**

도구 메시지에서 검색 범위 표시와 자동 편집 diff를 각각 확인했다. SSS 5회 모두 두 표시가 있었고 Base 5회에는 없었다. SSS의 시드 43과 44에서는 `capture.py` 편집 중 들여쓰기 오류를 감지해 해당 명령의 변경을 복구했다. 43에서는 바로 다음 명령으로 수정했고 44에서는 검색을 다시 수행했다. 두 패치 모두 공식 채점을 통과했다. [실행별 근거](trials.jsonl)의 `feedback_message_indices`는 출력 길이 제한을 거친 메시지의 0부터 시작하는 위치를 담는다. 복구 기능만 제거한 별도 대조군이 없어 이 기능이 성공에 필수였는지는 알 수 없다.

**공개 로그 검증**

저장소 루트에서 아래 명령을 실행하면 모델과 Docker 없이 도구 응답 및 10건의 집계를 검증할 수 있다. 원본 모델 대화, 채점용 테스트 및 API 키는 제출물에 포함하지 않았다.

```bash
CHECKS="$PWD/reproductions/E03-aci-sue-by-hseo1o2"
python3 "$CHECKS/verify.py"
python3 harness/summarize.py "$CHECKS" | diff -u "$CHECKS/summary.json" -
```

**재실행 방법**

3.4절까지 준비된 원본 E03의 `experiments/E03-aci-sue/reproduction` 폴더에서 실행한다. 재실행용 스크립트는 원래의 로컬 실행기에서 키 경로를 환경변수로 바꾸고 채점기 경로를 지정했다. `--run-paid` 명령은 유료 요청을 보내므로 비용 한도 합의 후 새 출력 폴더에서만 사용한다. `OPENROUTER_KEY_FILE`에는 키를 담은 파일 경로를 지정한다. 이후 명령은 저장된 결과를 오프라인으로 검증한다.

```bash
export PYTHONPATH="$PWD/src:$PWD/external/SWE-bench"
.venv/bin/python "$CHECKS/run_openrouter.py" --run-paid
.venv/bin/python "$CHECKS/export_openrouter.py"
.venv/bin/python "$CHECKS/../../harness/summarize.py" "$CHECKS"
.venv/bin/python scripts/qat_sev_report.py --success-config results/e03-router/plan.json \
  --run-root "$PWD" --output results/e03-router/metrics --model-name google/gemma-4-31b-it
```

## 4. 논의

**확인한 범위.** 실행 설정과 도구의 출력 차이는 재현했다. 고정 명령을 반복한 도구 점검과 모델이 직접 명령을 고른 추가 실험 모두 한 문제에 한정된다. 시드 다섯 개는 독립 과제 다섯 개로 볼 수 없다. 다른 과제로의 일반화와 원본 QAT 모델에서의 성능 향상은 판단할 수 없다.

**재현을 도운 요소.** 데이터 revision, 고정 ID 목록과 단일 문제 스모크가 있어 모델 가중치 없이 입력과 도구를 분리해 확인할 수 있었다.

**어려웠던 점.** 원본 README는 Linux x86-64를 요구한다. Docker 플랫폼만 지정해도 실행기가 호스트의 uv와 Python을 그대로 연결하므로 Mac에서는 컨테이너 초기화가 실패했다. Linux 실행 파일로 바꾼 뒤 같은 초기화와 작업 트리 검사가 통과했다.

**원 실험자와의 소통.** 아직 연락하지 않았다. 원본과 성능을 비교하려면 같은 QAT 모델을 제공할 수 있는 환경과 동일 조건의 공식 채점 집계가 필요하다.
