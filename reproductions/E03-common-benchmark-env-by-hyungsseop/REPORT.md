# E03-common-benchmark-env 교차 재현 — by hyungsseop

| 항목 | 내용 |
| --- | --- |
| 원 실험자 / 재현자 | `DonghoonPark12` / `hyungsseop` |
| 원본 | [PR #3](https://github.com/Pseudo-Lab/Agentproof/pull/3) · [실험 폴더](../../experiments/E03-common-benchmark-env) · `a454cd4` |
| 재현 코드 | `6784d33` (`upstream/main`, 원 코드 수정 없음) |
| 실행 기간 | `2026-12-14 ~ 2026-12-28` |
| 결론 | **일부 재현** · 원본에 비교할 모델 점수가 없어 README·CARD의 오프라인 환경, IPC, CLI, 데이터 4종을 원 코드 그대로 점검했다. Linux `setup_venv.sh` 가상환경에서는 구현된 항목이 모두 통과했지만, Windows 11과 Linux 기본 시스템 `python3`에서는 경로 하드코딩 때문에 단위 테스트가 실패했다. 실제 모델 평가는 미구현이라 산출할 수 없다. |

## 요약

원본 커밋(`a454cd4`)의 `experiments/E03-common-benchmark-env/` 코드를 고치지 않고 Windows 11(`Python 3.12.10`)과 Debian 12 Linux(시스템 `python3 3.11.2`, `uv 0.13.15` + CPython `3.12.16` `.venv`)에서 돌려 봤다. Linux에서 `setup_venv.sh`로 `harness`와 `example` 가상환경을 따로 만들고 실행하면 단위 테스트 2건(`0.805s`), 분리 venv 간 JSON Lines IPC 왕복(`0.0011s`), `run.py --list`·`--dry-run`, 데이터 3종(`locomo10.json`, `longmemeval_oracle.json`, `longmemeval_s_cleaned.json` 277MB)의 SHA-256과 문항 수가 문서와 그대로 맞았다. 반면 Windows 11과 `/usr/bin/python`이 없는 Debian 12 기본 `python3`에서는 `venv/bin/python`이 하드코딩돼 있어 `test_adapter_ipc.py`가 0/2 오류로 끝났고, `--compare`는 예외 처리가 빠져 raw Traceback(`exit 1`)이 떴다. 평가 실행 모듈 7개와 기준/개입 알고리즘이 아직 비어 있어서 유료 모델 호출은 0회다.

## 1. 재현 범위

원본 [CARD.md](../../experiments/E03-common-benchmark-env/CARD.md)와 [README.md](../../experiments/E03-common-benchmark-env/README.md)(`a454cd4`)는 아직 설계·뼈대 상태이고 `results/pilot/`에도 결과가 없다. 그래서 교차 재현 안내 중 *"비교할 원본 결과가 없는 경우: README만 보고 환경이 도는지 확인하고, 그 결과를 보고서에 적는다"* 에 맞춰 지금 실행할 수 있는 항목들을 코드 수정 없이 전부 확인했다.

- 가상환경 생성: `scripts/setup_venv.sh harness`, `scripts/setup_venv.sh example`
- IPC·어댑터: `test_adapter_ipc.py` 2건, 실제 분리된 두 venv(`src/.venv` ↔ `algorithms/example/.venv`) 간 JSON Lines 왕복, `ExampleAdapter`의 scope 격리·`top_k`·`close()`
- CLI 옵션: `--list`, `--dry-run`(LoCoMo, LongMemEval oracle / s_cleaned), `--answer-mode native` 거부(`exit 2`), `--repeats 5 --fake --resume --dry-run`, `--compare`, `--dry-run` 없이 실행 시 종료(`exit 2`), 미등록 알고리즘 거부(`exit 2`)
- 데이터 확인: `locomo10.json`, `longmemeval_oracle.json`, `longmemeval_s_cleaned.json`(277MB) SHA-256 및 문항 수 대조, `longmemeval_m_cleaned.json` URL HEAD 확인
- 코드·설정: `src/` 22개 `.py` 파일 구문 컴파일과 `NotImplementedError` 위치, `configs/baseline.json`·`configs/intervention.json` JSON 유효성

기준선/개입 메모리 알고리즘과 5회 반복 모델 평가는 원본 미구현이라 `N/A`다.

## 2. 방법

### 2.1 환경과 차이

| 항목 | 원 실험 (`CARD.md`, `a454cd4`) | 재현 환경 A (호스트) | 재현 환경 B (Linux VM) |
| --- | --- | --- | --- |
| OS | 미기재 (POSIX 추정) | Windows 11 (`NT 10.0.26300`) | Debian 12 Linux (`6.1.0-57-cloud-amd64`) |
| Python | 3.11+ / 3.12 (`uv`) | CPython `3.12.10` (`python.exe`) | 시스템 `python3 3.11.2` + `uv 0.13.15` CPython `3.12.16` `.venv` |
| 공통 환경 패키지 | `requirements.txt` | 표준 라이브러리만 테스트 | `openai==1.109.1`, `nltk==3.10.3`, `tiktoken==0.13.0` + `punkt_tab` (총 26패키지) |
| 모델 / API | 없음 (실행 전) | 없음 (`$0.00`) | 없음 (`$0.00`) |

### 2.2 실행 범위

원 코드를 건드리지 않고 오프라인 환경·IPC·CLI·데이터 4종을 점검했다. 유료 모델 호출은 없고 반복 비교는 해당 없다(`N/A`).

### 2.3 실행 명령

저장한 검증 요약과 원본 저장소 소스·데이터 체크섬이 맞는지 확인하려면 저장소 루트에서 아래 한 줄만 돌리면 된다(표준 라이브러리만 사용).

```bash
python3 reproductions/E03-common-benchmark-env-by-hyungsseop/verify.py
```

환경 점검을 직접 다시 돌릴 때는 `experiments/E03-common-benchmark-env/src`에서 아래 명령을 실행한다.

```bash
# 1) Windows 11 호스트
python -m unittest discover -s tests -v                                             # 0/2 ERROR
python run.py --list
python run.py --algorithm example --benchmark locomo --eval-metric F1 LLM-as-a-judge --dry-run
python run.py --algorithm example --benchmark longmemeval --eval-metric LLM-as-a-judge F1 BLEU --dry-run
python run.py --algorithm example --benchmark locomo --answer-mode native --dry-run # exit 2 (정상 거부)
python run.py --compare ../results/pilot/locomo                                     # exit 1 (미처리 Traceback)
python run.py --algorithm example --benchmark locomo --eval-metric F1 LLM-as-a-judge # exit 2

# 2) Linux Debian 12 — 시스템 python3 vs setup_venv.sh .venv
python3 -m unittest discover -s tests -v                                            # 0/2 ERROR (/usr/bin/python 없음)
bash scripts/setup_venv.sh harness                                                  # src/.venv 생성
bash scripts/setup_venv.sh example                                                  # algorithms/example/.venv 생성
.venv/bin/python -m unittest discover -s tests -v                                   # 2/2 PASS (0.805s)
.venv/bin/python run.py --list                                                      # example py3.12 준비됨
.venv/bin/python run.py --algorithm example --benchmark locomo --eval-metric F1 LLM-as-a-judge --dry-run
```

### 2.4 비용과 계산 자원

API 호출 0회(`$0.00`)다. Windows 11 호스트와 Debian 12 QEMU VM의 CPU만 썼고, Linux `.venv` 단위 테스트는 `0.805s`, 분리 venv 간 IPC `retrieve`는 `0.0011s` 걸렸다.

## 3. 결과

### 3.1 원 실험 재현 결과

**환경·CLI·IPC 점검**

| 검증 항목 | 원 실험 (`a454cd4`) | Windows 11 (`3.12.10`) | Linux 시스템 `python3` | Linux `setup_venv.sh` `.venv` (`3.12.16`) |
| --- | --- | --- | --- | --- |
| `scripts/setup_venv.sh harness` | 스크립트 제공 | 미실행 (Bash/POSIX 전용) | — | **PASS** (26패키지 + `punkt_tab`) |
| `scripts/setup_venv.sh example` | 스크립트 제공 | 미실행 (Bash/POSIX 전용) | — | **PASS** (`algorithms/example/.venv`) |
| `test_adapter_ipc.py` (2건) | 2/2 PASS | **0/2 ERROR** | **0/2 ERROR** | **2/2 PASS** (`0.805s`) |
| 실제 분리 venv 간 IPC (`harness` ↔ `example`) | 설계 목표 | — | — | **PASS** (`0.0011s`, `D1:1` 일치) |
| `ExampleAdapter` scope 격리·`top_k`·`close()` | 설계 목표 | **PASS** (`close` 후 `KeyError`) | — | — |
| `run.py --list` | PASS | PASS (`venv 없음`) | — | **PASS (`example py3.12 준비됨`)** |
| `run.py --dry-run` (LoCoMo / LongMemEval-S / Oracle) | PASS | **PASS** (`dataset_exists: true`, `python_exists: false`) | — | **PASS** (`dataset_exists: true`, `python_exists: true`) |
| `run.py --answer-mode native --dry-run` (`example`) | 능력 검사 거부 | **PASS (`exit 2` 정상 거부)** | — | — |
| `run.py --repeats 5 --fake --resume --dry-run` | 옵션 파싱 | **PASS (`exit 0`)** | — | — |
| `run.py --compare ../results/pilot/locomo` | 미구현 | **WARN (`exit 1` raw Traceback)** | — | — |
| `run.py` (`--dry-run` 미지정) | `exit 2` | PASS (`exit 2`) | — | PASS (`exit 2`) |
| `src/` 전체 22개 `.py` 구문 컴파일 & `configs/*.json` | — | **22/22 PASS** (7개 모듈 `TODO` 확인) | — | — |
| 기준선 / 개입 모델 평가 (5회 반복) | 미실시 (`N/A`) | N/A (미구현) | N/A (미구현) | N/A (미구현) |

**데이터셋 4종 확인 (`data/README.md` 대조)**

| 파일 | 크기 | SHA-256 일치 | 실제 파싱 결과 (`CARD.md` / `data/README.md` 대조) |
| --- | ---: | :---: | --- |
| `locomo10.json` | 2,805,274 B | **일치** (`79fa87e9...`) | 대화 10개 · cat1(282), cat2(321), cat3(96), cat4(841) = **cat1–4 1,540문항** + cat5 **446문항** |
| `longmemeval_oracle.json` | 15,388,478 B | **일치** (`821a2034...`) | 질문 **500문항** |
| `longmemeval_s_cleaned.json` | 277,383,467 B | **일치** (`d6f21ea9...`) | 질문 **500문항** (원본에서 미재확인했던 파일까지 추가 확인) |
| `longmemeval_m_cleaned.json` | 2,737,100,077 B (~2.74 GB) | HEAD `200 OK` | URL 접근만 확인 (용량이 커서 본문 다운로드 생략) |

세부 기록은 [`verification_summary.json`](verification_summary.json)에 담아 두었다.

## 4. 논의

Linux에서 `scripts/setup_venv.sh`로 `harness`와 `example` 가상환경을 세팅하면 현재 구현된 오프라인 범위(가상환경 분리, JSON Lines IPC, CLI 옵션과 데이터 체크)는 코드 수정 없이 그대로 돌아간다. 데이터 3종(277MB `longmemeval_s_cleaned.json` 포함)의 해시와 문항 수도 문서와 일치했다.

다만 `src/harness/registry.py:27`에 `self.venv / "bin" / "python"`이 고정돼 있고 `test_adapter_ipc.py:26`이 `Path(sys.executable).parents[1]`을 가정하고 있어서, Windows 11이나 `/usr/bin/python`이 없는 Debian 12 기본 `python3`에서는 단위 테스트가 `FileNotFoundError`로 막힌다. 또 `src/run.py`의 `--compare`는 `NotImplementedError` 예외 처리가 빠져 `exit 1` Traceback이 그대로 나온다. 실제 평가 모듈 7개(`runner.py`, `metrics.py`, `answer.py`, `judge.py`, `report.py`, `locomo.py`, `longmemeval.py`)와 기준/개입 알고리즘이 아직 비어 있어 모델 성능이나 비용은 비교할 수 없다.
