# E03 aci-sue 교차 재현 — hseo1o2

| 항목 | 내용 |
| --- | --- |
| 원 실험자 / 재현자 | muuty / hseo1o2 |
| 원본 | [PR #14](https://github.com/Pseudo-Lab/Agentproof/pull/14) · [QAT 재현 패키지](https://github.com/Pseudo-Lab/Agentproof/tree/1296c33d57979fedc086b67aa5dbbc89a2da5dbe/experiments/E03-aci-sue/reproduction) · `1296c33d57979fedc086b67aa5dbbc89a2da5dbe` |
| 재현 코드 | `c0dd70b3664ed193a3b900db3bb92b28be78d7c1` |
| 실행일 | 2026-12-22 |
| 결론 | **일부 재현** · 입력 준비, 도구 동작과 공식 채점 경로 확인. 모델의 문제 해결률은 측정하지 못했다. |

## 요약

공개 패키지의 네 인터페이스와 세 시드에서 동일한 SWE-bench Verified 100문제를 준비했다. 공식 이미지에서 동일한 검색과 편집을 반복하자 SSS G+E는 5회 모두 함수 문맥과 변경 내역을 보여줬고, Base는 5회 모두 검색 일치 행만 보여줬다. 열 번의 실행에서 만들어진 패치는 동일했다. 모델이 이 정보를 활용해 문제를 더 잘 푸는지는 확인하지 못했다.

## 1. 재현 범위

[원본 README](https://github.com/Pseudo-Lab/Agentproof/blob/1296c33d57979fedc086b67aa5dbbc89a2da5dbe/experiments/E03-aci-sue/reproduction/README.md)의 QAT 실행 경로를 선택했다. 원본 커밋에는 비교할 QAT 추론 기록과 공식 채점 집계가 없었다. CARD의 과거 Lite 5문제는 모델 설정·과제·도구가 달라 비교에서 제외했다.

- 전체 입력 준비와 README의 Docker 설치 점검, 테스트 네 파일을 실행했다.
- 도구 동작 점검은 원본 `smoke.json`이 지정하고 고정 100개에도 포함된 `pytest-dev__pytest-5262` 한 문제로 제한했다. 이슈의 정답 패치를 사용하지 않았다.
- SWE-bench 공식 채점은 대조 패치에만 수행했다. 모델이 생성한 패치에 대한 채점은 미실시다. **조건별 5회는 도구 점검 횟수**다. 모델 실험의 최소 반복 요건은 미충족이다. 모델 시도에 해당하는 `trials.jsonl`과 `summary.json`은 생성하지 않았다.

## 2. 방법

### 2.1 환경과 차이

호스트는 macOS 26.5 arm64, 메모리 24 GiB다. Docker Engine 29.6.2에서 Linux amd64 이미지를 에뮬레이션했다. CPython 3.12.11과 uv 0.11.19를 사용했다. SWE-bench와 데이터셋 revision, 원본 설정과 입력 파일의 해시는 [inputs.json](inputs.json)에 있다. [도구 로그](tool_checks.jsonl)에 실제 Docker 이미지 ID와 작업 대상의 base commit을 남겼다.

원본 모델은 `google/gemma-4-31B-it-qat-w4a16-ct` revision `52f3f65bc7a02d555763bc923bd1d9094898219d`다. 이 Mac에서 원본 vLLM용 NVIDIA GPU와 실행 중인 로컬 모델 서버를 확보하지 못했다. 외부 모델로 대체하지 않았다.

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

GPU 사용과 모델 요청은 0회로 API 비용은 $0이다. CPU에서 실행한 본 점검 열 건은 컨테이너 생성부터 정리까지 합계 87.888초였다. Base 16.540초, SSS 71.348초로 컨테이너별 의존성 설치와 에뮬레이션이 포함된다. 모델 지연시간이나 효율을 비교할 수 없다.

## 3. 결과

### 3.1 원본과 비교

| 점검 항목 | 원본 PR #14 | 이번 실행 |
| --- | --- | --- |
| README 테스트 | 통과 69, 건너뜀 18 | Linux에서 통과 69, 건너뜀 18 |
| 공식 Docker 스모크 | 통과 | Mac에서 실행 파일 오류, Linux 바이너리 연결 후 통과 |
| 본실험 입력 준비 | 설정별 100개 | 12개 설정 모두 100개, 동일 SHA-256 |
| Base 및 SSS 문제 해결률·반복 신뢰성 | 공개 집계 없음 | 두 조건 모두 추론 0회, 산출 불가 |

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

[준비 스크립트](prepare_pairs.py)로 원본 smoke 문제 한 개의 Base와 SSS 설정을 각 5개씩 생성하고 대조했다. 원본 시드 42·43·44와 추가 시드 45·46을 사용하며 쌍마다 조건 순서를 교대한다. 모델 ID, 시드, 추론 시간 한도 600초, 과제 ID 및 아직 추론 결과가 없음을 검사했다. 시드 추가와 작업자 1명으로의 축소는 원본 본실험과 다른 점이다. 아래 명령은 실행 계획만 생성한다.

```bash
.venv/bin/python "$CHECKS/prepare_pairs.py"
```

## 4. 논의

**확인한 범위.** 실행 설정과 도구의 출력 차이는 재현했다. 한 문제의 고정 명령을 반복했으므로 독립 과제에서의 해결률, 반복 신뢰성 또는 성능 향상을 추정할 수 없다.

**재현을 도운 요소.** 데이터 revision, 고정 ID 목록과 단일 문제 스모크가 있어 모델 가중치 없이 입력과 도구를 분리해 확인할 수 있었다.

**어려웠던 점.** 원본 README는 Linux x86-64를 요구한다. Docker 플랫폼만 지정해도 실행기가 호스트의 uv와 Python을 그대로 연결하므로 Mac에서는 컨테이너 초기화가 실패했다. Linux 실행 파일로 바꾼 뒤 같은 초기화와 작업 트리 검사가 통과했다.

**원 실험자와의 소통.** 아직 연락하지 않았다. 원본과 성능을 비교하려면 같은 QAT 모델을 제공할 수 있는 환경과 동일 조건의 공식 채점 집계가 필요하다.
