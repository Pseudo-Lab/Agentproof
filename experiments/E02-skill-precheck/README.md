# E02 — 스킬 적용 전 확인 하네스

맞지 않을 수도 있는 스킬을 받은 에이전트에게, 스킬을 읽은 직후 "적용 전에 전제를 현재 과제·입력·환경과 대조하라"는
메시지를 한 번 넣으면 메시지가 없을 때(B)보다 최종 산출물 정답률이 오르는지 본다. 일반 확인 메시지(C)와 확인할 위치 유형을 알려주는 메시지(C2)를, 근거가 계약에 지시된 경우(L2)와 지시되지 않은 경우(L3)에서 비교한다(설계 v3). 설계와 결과는 [CARD.md](CARD.md).

## v6 · 동일 초안의 사후 검증 비교

[프로토콜](analysis/V6_PROTOCOL.md) · [실행기](src/run_v6.py) · [60개 초안과 분기별 판정](results/v6/paired-002/paired_trials.csv) · [집계](results/v6/paired-002/paired_summary.json)

이 폴더에서 Python 3.10 이상으로 실행한다. 아래 두 명령은 저장된 결과만 읽는다.

```sh
python3 src/verify_v6.py results/v6/paired-002
python3 src/analyze_v6.py results/v6/paired-002
```

첫 명령은 소스 해시, 저장 파일의 두 환경별 채점, 비용 원장, 분기 메시지, 입력 균형, CSV와 JSON 일치를 검사한다.
두 번째 명령은 조건별 결과를 출력한다. 원자료는 CSV의 run과 id로 `results/v6/<run>/<id>/`를 찾는다.
`draft/`는 공통 초안이고 A는 일반, B는 전제, C는 전제와 경로를 준 검증이다. 각 폴더에는 산출물, 지표,
도구 기록이 있다. 세 분기의 trace에는 초안 이후의 항목만 있다. 암호화된 추론 정보는 저장하지 않았다.

paired-001은 인증 실패로 모델 응답이 없어 비용 상한만 이월했다. 검증은 paired-002부터 시작한다. paired-002에서 HTTP 503으로 7묶음이 중단됐다.
7묶음 중 3개는 초안을 완성한 뒤 후속 분기에서, 4개는 초안 단계에서 중단됐다. 중단 경위와 관계없이
전부 같은 시드와 순서로 처음부터 다시 실행했다([복구 코드](src/recover_v6.py), paired-003).
분석은 최초 53묶음과 재실행 7묶음을 합치며, 원 시도의 부분 분기를 보관하고 별도 비용으로 집계한다.
중단된 시도를 제외한 60묶음에서 미완료 분기는 0개였다. 결과가 나온 뒤의 운영상 변경은 이 복구 절차다.
중립 사전 메시지와 세 분기의 실행 조건은 변경하지 않았다. 모델 스냅샷 이름과 소스 해시는 각 manifest에 기록했다.

완결된 60묶음의 공통 초안 비용 0.5191065달러는 한 번만 발생했다. 조건별 성공당 비용은
각 정책을 따로 배치할 경우를 가정해 공통 초안 비용과 해당 분기 비용을 더한 뒤 최종 성공 수로 나눴다.
각 조건에 배분한 초안 비용을 세 번 합산하지 않는다. 할인 전 토큰 기준이며 청구서 금액과 다를 수 있다.
60묶음에 1.441527달러, 중단된 실행에서 확인된 토큰까지 합해 1.507009달러로 추산했다.
미확정 요청의 예약액을 더한 상한은 1.768873달러다. 자세한 내역은 집계 JSON의 `billing`에 있다.
오프라인 검증에는 API 키와 Docker가 필요 없다. 실제 모델을 호출하는 `--real` 실행에는
실행기에 고정된 Docker 이미지가 로컬에 있어야 한다. 이 저장소는 해당 이미지를 배포하지 않는다.

## v5 오프라인 추가 실험

v5에서 에이전트가 고치지 못한 오답을 환경 검사로 탐지할 수 있었는지 저장된 산출물로 확인한다.
Python 3.10 이상과 시스템 시간대 데이터(Asia/Seoul)가 필요하다. 이 폴더에서 아래 한 줄로 확인한다.

```sh
python3 src/audit_verification.py
```

기존 최종 파일 645개와 v5 첫 완료 180개를 과제별 두 환경에서 채점한다. 이어서 새 입력 100개씩으로
정답·반대 환경·누락·국소 오류를 만들어 전체 채점기와 두 부분 검사를 대조한다. 보관된 에이전트 코드는
실행하지 않는다. 기본 동작은 [집계](analysis/verification_audit.json)와 [첫 오답 23건](analysis/verification_cases.csv)의
일치 확인이다. 분석을 변경한 뒤에만 `--write`로 이 두 파일을 갱신한다. CSV의 pass는 검사 통과를 뜻하므로
오답에서 `probe_pass=0`은 탐지 성공이다. 각 원자료는 `results/v5/report-v5-001/traces/<trial_id>/`에서 찾는다.
이 사후 검사는 에이전트에게 제공하지 않았다.

## 요구 사항

- Python 3.10+ (표준 라이브러리만), `curl`
- 실제 실행 시 레포 루트 `.env`에 `OPENAI_API_KEY` (커밋 금지, `.gitignore`에 포함)

## 실행

레포 루트가 아니라 이 폴더에서 실행한다.

```sh
cd experiments/E02-skill-precheck

# 1) API 없이 채점기·조작 점검 (oracle 통과, 스킬 그대로 적용 시 E0 통과·E1 실패, 손상 출력 실패)
python3 src/check_graders.py > /dev/null && echo OK

# 2) API 없이 배관 점검 (scripted mock client — 결과로 쓰지 말 것)
python3 src/run.py --plan configs/plan_pilot_v3.json --run-id mock-001 --mock

# 3) 실제 실행 (유료). run-id는 매번 새로
python3 src/run.py --plan configs/plan_pilot_v3.json --run-id pilot-00X
python3 src/run.py --plan configs/plan_main.json --run-id main-001

# 4) 분석 다시 만들기 / 공통 요약 검증
python3 src/analyze.py results/<stage>/<run-id>
python3 ../../harness/summarize.py results/<stage>/<run-id>
```

## 구성

| 경로 | 내용 |
| --- | --- |
| `src/tasks.py` | 과제 3개 × E0/E1 × L2/L3 작업 공간 생성, 계약, 채점기, oracle/literal 참조 풀이 |
| `src/agent.py` | 도구 4개(read_skill, read_file, write_file, run_python) 단일 에이전트 루프, C/C2 확인 메시지 1회 삽입, 한도 |
| `src/openai_http.py` | Responses API 최소 클라이언트(curl, 자동 재시도 없음, 키는 stdin으로 전달) |
| `src/run.py` | plan 파일대로 실행, manifest·trials·trace·요약 기록 |
| `src/analyze.py` | 사전 등록 비교(P1·P2·S1·S2·M1), 칸별 성공 수, 근거 파일 열람 여부, 비용 |
| `src/check_graders.py` | API 없는 채점기·조작 점검 |
| `skills/` | 고정 스킬 3개 (graph·csv는 SkillsBench `f860ecf` 발췌, events는 자체 작성) |
| `configs/` | 모델·한도·단가, 조건 A/B/C/C2, 실행 계획 (`plan_pilot*.json`의 v1·v2 계획은 이전 코드용 기록) |
| `results/pilot/` | 파일럿 1차·2차 소규모 실행 기록 |
| `results/main/` | 파일럿 2차 확장 실행 기록 (폴더 이름은 실행 당시 기준) |
| `sb/`, `results/sb/` | 파일럿 3차(SkillsBench, Docker) 실행기와 기록. 최종 설계 본실험도 이 실행기를 쓴다 |

## 결과 파일

`results/<stage>/<run-id>/`

- `manifest.json`: 모델·한도·단가, 해시(스킬·프롬프트·도구·코드), 실행 순서, commit
- `trials_all.jsonl`: 모든 trial (A 포함, E02 필드)
- `trials.jsonl` / `summary.json`: v3 main-002와 W6·W8 재실행에서는 B→baseline, C2→intervention으로 집계한다. C는 별도 ablation 파일에 있다.
- `analysis.json`: E02 분석
- `traces/<trial>/trace.json`, `traces/<trial>/output/`: 모델·도구 기록(암호화된 reasoning 제거)과 최종 산출물

## 알려진 차이·한계

- `run_python`은 임시 작업 공간에서 `python -I` 하위 프로세스로 실행하고 API 키를 포함한 사용자 환경 변수를 넘기지 않는다.
  설계의 "네트워크 없는 컨테이너"는 아직 아니다.
- 정답 파일은 디스크에 쓰지 않고 채점 시 seed로 다시 계산한다. 에이전트 도구 인자에 레포 경로가 나오면 `leak_flags`로 표시한다.
- graph·csv 스킬 발췌 출처: <https://github.com/benchflow-ai/skillsbench/tree/f860ecf02ef53412a030f8661c83d644b739ff01/tasks> (Apache-2.0).
  csv 발췌는 pandas/numpy 의존만 표준 라이브러리로 바꿨고, 원문의 "이 데이터셋에서 쉼표는 소수점" 주석은 그대로 뒀다.

## 기술보고서 보강 실험 v5

v3/v4 결과에서 제기된 요구사항 명시·추가 턴·실패 분류 문제를 분리하기 위한 **새로운 통제 실험**이다. 최종 7과제 확증 본실험과 다르다.

- [실행 전 프로토콜](analysis/V5_PROTOCOL.md)
- [독립 설계 검토](analysis/DESIGN_REVIEW.md)
- [기술보고서 연구 파트](../../report/e02-skill-precheck.md)
- `src/agent_v5.py`: 공통 권한 지시, B/N/C2/V/P, 첫 완료 snapshot, 원자적 비용 예약
- `src/run_v5.py`: 서로 다른 입력 5개, L3 150회 + L2 기준선 30회, trial별 원자료
- `src/analyze_v5.py`: 과제별 성공 수, 과제 단위 차이, E0/E1 상호작용, 산출물 전이

아래는 **API 호출 없는** 검사·집계 명령이다. 실제 실행은 별도의 명시적인 예산 승인 안에서만 한다.

```sh
# 레포 루트
python3 -m unittest discover -s experiments/E02-skill-precheck/src -p 'test_*.py'
python3 -m unittest discover -s harness

# 실험 폴더
cd experiments/E02-skill-precheck
python3 src/analyze_v5.py results/v5/report-v5-001
python3 src/sensitivity_v5.py  # 사후 보충 분석: 입력 쌍·과제 제외·사후 행동 전수
python3 src/build_chapter.py

# 모의 배관 점검: 실제 모델 성능으로 사용 금지, 새 run-id 필요
python3 src/run_v5.py --run-id mock-v5-YOUR-UNIQUE-ID --mock
```

실제 v5의 설정은 `configs/plan_v5_report.json`이다. 실행기는 기존 세션의 선행 실행과 이미 실행한 실제 v5까지 비용을 합산한다. 새로운 run-id를 사용해도 예산이 새로 생기지 않는다. 비용을 확정할 수 없는 API 실패는 요청 상한으로 보수적으로 계상한다.

`results/v5/<run-id>/traces/<trial>/before_post/`와 `output/`에는 각각 첫 완료 시점과 마지막 산출물이 있다. `skill_consistent_mismatch`는 E1에는 틀리지만 **E0 전체 채점 기준을 통과하는 출력**을 뜻한다. 스킬을 따른 심리적 이유나 인과적 앵커링의 판정은 아니다. 혼합 오류는 `other_error`로 남긴다.

이전 추가 SkillsBench 실행 `w6-sb-20261109b`는 컨테이너 도구 timeout 후 자식 프로세스가 남는 문제를 관찰해 33/72회에서 중단했다. 진행 중 trial의 미기록 청구 상한 $0.63은 manifest에 별도 남겼다. 해당 실행을 완전한 재현 결과로 사용하지 않는다. 기존 v4 timeout 실행기를 수정 완료한 것은 아니다.
