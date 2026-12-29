# E05 교차 재현 — by daclouds

| 항목 | 내용 |
| --- | --- |
| 재현자 | [daclouds](https://github.com/daclouds) · Codex 클라우드에서 실행 |
| 원 실험자 | [hyungsseop](https://github.com/hyungsseop) |
| 원본 실험 commit | [PR #10](https://github.com/Pseudo-Lab/Agentproof/pull/10) · [`130ff6caec82548687d06a3f366207ee095458f5`](https://github.com/Pseudo-Lab/Agentproof/tree/130ff6caec82548687d06a3f366207ee095458f5/experiments/E05-memory-applicability) |
| 재현 코드 commit | 동일 커밋의 `reproduce.py`와 `contrastive_filter.py` 사용 · [코드·입력 해시](source.sha256) · [로컬 관측](observe.py) 및 [검증 코드](verify.py) 별첨 |
| 실행 기간 | 2026-12-15 (KST) |
| 결론 | **일부 재현** |

## 요약

- **재현 범위** — ALFWorld에서 과거 기록을 한 번 압축해 제공하면 무기억과 기억 없는 사전 계획보다 성공률이 높아지는지 확인했다.
- **방법** — PR #10이 제공한 게임 4개에서 조건별 5회씩 총 60회를 계획했다. 새 실행 41회가 끝났고, API 오류로 4회가 중단됐으며 이후 15회는 시작하지 못했다. 원본과 같은 Gemma 4 31B 모델, Parasail FP8과 공식 게임 판정을 사용했다.
- **결과** — 세 조건에서 모두 5회를 채운 사과 가열 과제는 무기억 0/5, 사전 계획 3/5, 기억 압축 5/5였다. 원본과 같이 기억 압축이 가장 높았다. 사전 계획만으로도 성공한 점은 원본과 달랐다.
- **쉬웠던 점** — 게임 파일, 과거 기록과 비교 코드가 한 패키지에 있어 별도 데이터 다운로드 없이 플레이할 수 있었다.
- **어려웠던 점** — 공급자 요청 제한과 실행 중단이 있었다. 원본의 3자 요약에 없는 토큰 수와 행동 기록을 별도로 수집했다.
- **원 실험자와의 소통** — 원 실험자와의 범위·예산 협의 여부는 확인하지 못했다. 이번 작업에서 별도 연락은 하지 않았다.

## 1. 재현 범위

[원본 실험 카드 8절](https://github.com/Pseudo-Lab/Agentproof/blob/130ff6caec82548687d06a3f366207ee095458f5/experiments/E05-memory-applicability/CARD.md#81-개입-방법-선택적-기억-압축-gated-memory-compression)의 세 가지 주장을 점검했다.

1. 선택적 기억 압축이 무기억보다 과제 성공률을 높이는가?
2. 같은 모델이 실행 전에 한 번 계획만 세워도 비슷한 효과가 나는가?
3. 같은 과제에서 반복할 때마다 성공하는가? 성공 1건에 드는 비용은 얼마인가?

[PR의 W9 교차 재현 안내](https://github.com/Pseudo-Lab/Agentproof/blob/130ff6caec82548687d06a3f366207ee095458f5/experiments/E05-memory-applicability/README.md)에 게임과 원본 기억이 함께 있는 4개 과제를 모두 골랐다. 실행 결과를 보고 과제를 추가하거나 제외하지 않았다. 이 4개는 원 실험의 기억 제거 비교에 사용된 묶음으로, 전체 11개보다 원본 개입 성공률이 높다. 나머지 7개와 SWE-Bench Pro V2는 기존 로그 검증에만 포함했다.

## 2. 방법

### 2.1 환경과 차이

- Debian GNU/Linux 13 x86_64, AMD EPYC 9V45 기반 클라우드 환경(2 vCPU 할당량, 메모리 8 GiB), Python 3.12.14, ALFWorld 0.4.2, TextWorld 1.8.0. [설치 버전](requirements.txt)을 기록했다. 게임은 CPU에서 실행했고 모델 추론은 외부 API를 사용했다. 공급자의 GPU 기종은 공개 응답에서 확인할 수 없었다.
- OpenRouter `google/gemma-4-31b-it`, Parasail FP8 고정, `temperature=0`, 추론 모드 비활성화, 행동당 최대 출력 256토큰, JSON 스키마 강제. 별도 seed를 전달하지 않았다. 제공자가 실제로 사용한 가중치 스냅샷은 확인할 수 없다.
- 모델은 매 단계 실행 가능한 명령 중 하나를 고른다. 공식 TextWorld의 `state.won`이 참이면 성공이다. 게임 파일과 과거 기억 4쌍의 SHA-256을 과제 목록과 대조했다. 완료 후 저장된 행동을 게임에 다시 입력해 매 단계 판정을 확인했다. 이 검증은 반복 수에 포함하지 않았다.
- W8 원 실험은 반복별 실행 순서를 교차했다. 공개 단독 재현기는 무기억 → 사전 계획 → 기억 압축 순으로 고정한다. 과제별 프로세스를 병렬로 실행했다. 모델과 과제는 유지했지만 실행 순서와 공급자 상태의 영향은 분리할 수 없다.

### 2.2 실행 범위

| 조건 | 실행 전 입력과 처리 | 본 실행에 제공한 정보 |
| --- | --- | --- |
| 기준선 | 사전 호출 없음 | 현재 과제와 현재 실행 기록 |
| 사전 계획 | 과거 기억 없이 현재 목표와 초기 관찰로 계획 1회 생성 | 기준선 입력과 계획 노트 |
| 개입 | 현재 과제와 과거 원문으로 재사용할 절차, 복사할 수 없는 세부사항, 확인할 항목을 한 번 추출 | 원문을 제거하고 채택 시에만 기준선 입력에 압축 노트 추가 |

계획은 조건별 4과제 × 5회였다. PR의 2회 반복을 시작한 뒤 [W10 안내](https://app.notion.com/p/30ce81e5bbb58376927901f1bb0d6933)의 최소 반복 기준을 확인해 전 과제에 동일하게 3회를 추가 배정했다. 각 묶음의 로컬 반복 번호를 1~2회와 3~5회로 연결했다. 사용자가 승인한 비용 상한은 총 US$10이다.

### 2.3 실행 명령

원본 커밋의 `experiments/E05-memory-applicability/`에서 실행한다. `R`은 이 보고서가 있는 폴더의 절대 경로다. 첫 블록은 저장된 결과만 검증한다.

```bash
python3 -m pip install -r "$R/requirements.txt"
sha256sum -c "$R/source.sha256"
python3 src/w8_gated_memory/analyze_w8.py
python3 "$R/verify.py" --include-interrupted
python3 ../../harness/summarize.py "$R"
python3 ../../harness/summarize.py "$R/ablation"
```

아래는 새 API 호출용 명령이다. 별도의 빈 출력 디렉터리와 사용하지 않은 실행 ID가 필요하다. `OPENROUTER_API_KEY`는 환경 변수로 주입한다. 관측·검증 파일을 보존하고 새 결과를 분리하기 위해 `NEW`에 새 경로를 지정한다.

```bash
mkdir -p "$NEW/live" "$NEW/offline"
cp "$R"/{observe.py,resume.py,verify.py,source.sha256} "$NEW/"
python3 "$NEW/observe.py" "$NEW/live/filter.jsonl" --mode filter --case cooling_holdout
for case in cooling_holdout two_objects acquisition_heating acquisition_cleaning; do
  for n in 2 3; do
    job="$case"
    if [ "$n" = 3 ]; then job="${case}_r345"; fi
    python3 -u "$NEW/observe.py" "$NEW/live/$job.jsonl" --mode full \
      --case "$case" --repeats "$n" --run-id "w9-$job" > "$NEW/live/$job.txt" 2>&1 || exit 1
    dir="results/repro/w9-$job"
    python3 ../../harness/summarize.py "$dir" > "$dir/summary.json" || exit 1
    cp -r "$dir" "$NEW/live/"
  done
done
python3 "$NEW/verify.py"
```

명령은 읽기 쉽게 과제별 순차 실행으로 적었다. 실제 실행에서는 서로 다른 과제가 동시에 진행됐다.

### 2.4 비용과 계산 자원

| 구분 | 입력 토큰 | 출력 토큰 | 사용액(USD) |
| --- | ---: | ---: | ---: |
| 가열 · 무기억 | 92,780 | 1,588 | 0.01144180 |
| 가열 · 사전 계획 | 82,761 | 1,943 | 0.01034591 |
| 가열 · 기억 압축 | 65,191 | 1,890 | 0.00888729 |
| 나머지 세 과제 · 중단 전 사용분 포함 | 486,830 | 12,175 | 0.06222730 |
| 필터 단독 점검 | 1,163 | 227 | 0.00026525 |
| 전체 | 728,725 | 17,823 | 0.09316755 |

[사용량 집계](verified.json)는 중복 없는 응답 ID 586개의 OpenRouter `usage.cost`를 합산했다. 사전 호출은 해당 조건에 포함하고 두 비교에 공통인 개입은 한 번만 셌다. 첫 필터 응답부터 마지막 유효 응답까지 22분 28초가 걸렸다. 이후 최종 재시도 종료까지 포함하면 약 27분이다. 설치와 사후 검증은 제외했다. 실행기가 개별 소요 시간을 남기지 않아 조건별 속도는 비교하지 않았다.

## 3. 결과

### 3.1 원 실험 재현 결과

원본의 [11과제 집계](offline/alfworld-11tasks-r2.json)는 무기억 0/22, 개입 11/22다. 직접 비교를 위해 [원본 11과제 로그](https://github.com/Pseudo-Lab/Agentproof/tree/130ff6caec82548687d06a3f366207ee095458f5/experiments/E05-memory-applicability/results/w8/alfworld-11tasks-r2)와 [원본 사전 계획 비교 로그](https://github.com/Pseudo-Lab/Agentproof/tree/130ff6caec82548687d06a3f366207ee095458f5/experiments/E05-memory-applicability/results/w8/alfworld-ablation-precheck-4tasks-r2)에서 세 조건 모두 5회 완료한 유일한 과제인 사과 가열(acquisition_heating)만 골라 공식 집계기로 다시 계산했다.

[원본 기준선·개입](offline/matched-main.json) · [원본 사전 계획·개입](offline/matched-precheck.json) · [재현 기준선·개입](summary.json) · [재현 사전 계획·개입](ablation/summary.json)

| 조건 | 원 실험 성공 (n/N) | 재현 성공 (n/N) | 원 실험 반복 신뢰성 | 재현 반복 신뢰성 | 재현 비용 / trial |
| --- | --- | --- | --- | --- | --- |
| 기준선 | 0/2 | 0/5 | 0/1 | 0/1 | US$0.002288 |
| 개입 | 2/2 | 5/5 | 1/1 | 1/1 | US$0.001777 |
| 사전 계획 | 0/2 | 3/5 | 0/1 | 0/1 | US$0.002069 |

반복 신뢰성은 모든 반복에 성공한 과제의 비율이다. 분모는 과제 1개이며, 모든 반복의 기준은 원본 2회와 재현 5회다. 재현 [1~2회](live/acquisition_heating.txt)만 보면 무기억 0/2, 개입 2/2, 사전 계획 1/2였다. [3~5회](live/acquisition_heating_r345.txt)까지 포함해 개입은 5회 모두 9번째 행동에서 성공했다. 무기억은 매번 16행동 한도를 소진했다.

### 3.2 원 실험을 넘어선 결과

세 조건을 전부 마친 과제·회차끼리 짝지으면 13묶음이다. 주 결과인 가열 과제를 포함한 보조 집계이며 별도 실행을 더한 값이 아니다.

| 과제 | 행동 한도 | 완료한 비교 회차 | 무기억 | 사전 계획 | 기억 압축 |
| --- | ---: | --- | ---: | ---: | ---: |
| 사과 가열 | 16 | 1~5 | 0/5 | 3/5 | 5/5 |
| 상추 냉각 | 12 | 1~4 | 0/4 | 0/4 | 2/4 |
| 그릇 세척 | 14 | 1~2 | 0/2 | 1/2 | 2/2 |
| 후추통 두 개 옮기기 | 18 | 1, 3 | 0/2 | 2/2 | 2/2 |
| 합계 | | 13묶음 | 0/13 | 6/13 | 11/13 |

[전체 시도 현황](coverage.json)에서 완료 41회 중 39회를 짝지었다. 후추통 2회차는 무기억과 사전 계획만 끝나 둘 다 실패했고, 개입이 중단돼 이 두 결과는 보조 비교에서 제외했다. [중단된 묶음의 행동·비용 기록](partial_batches.json)은 별도로 보존했다. 원본의 [같은 네 과제](offline/matched-4.json)에서는 무기억 0/8, 기억 압축 8/8이었고 [사전 계획](offline/alfworld-ablation-precheck-4tasks-r2.json)은 0/8이었다. 과제별 반복 수가 달라 단순 합계의 차이를 효과 크기로 해석하기 어렵다.

## 4. 논의

### 4.1 차이와 해석

가열 과제에서는 기억 압축이 무기억보다 100%p, 사전 계획보다 40%p 높았다. 실패한 시도의 비용까지 합한 성공 1건당 비용은 기억 압축 US$0.00178, 사전 계획 US$0.00345다. 무기억은 성공이 없어 계산할 수 없다. 사전 계획만으로도 성공했으므로 무기억 대비 개선 전부를 기억의 효과로 돌리기는 어렵다. 한 과제만 5회를 채웠고, 실행 중단으로 표본 구성이 바뀌었다.

냉각 과제 첫 회에는 압축을 적용했지만 11번째 행동에서야 상추를 집고 12번째에 냉장고에 도착했다. 두 번째에는 8번째 행동으로 냉각을 마친 상추를 조리대에 올렸다. [두 실행 기록](live/cooling_holdout.txt)은 절차를 채택해도 물체를 찾는 데 걸리는 행동 수가 성공 여부에 영향을 줄 수 있음을 보여 준다. 같은 과제의 반복을 독립적인 과제로 해석하거나 SWE-Bench로 일반화할 수 없다.

### 4.2 쉬웠던 점

공식 게임과 무수정 기억이 함께 제공됐다. 단독 실행기의 세 조건에 같은 행동 한도와 채점기가 적용됐다. [필터 단독 점검](live/filter.txt)에서 모델은 냉각 절차를 채택하고 사과와 식탁을 복사 금지 목록에 넣었다. 안내 예시의 `lettuce 2`까지 명시하지는 않았다.

### 4.3 어려웠던 점

OpenRouter에서 HTTP 429와 빈 응답의 HTTP 404가 반복됐다. 원본은 전체 묶음이 끝나야 결과를 쓰므로 별도 관측기로 응답마다 사용량과 계획을 보관했다. 추가 반복과 복구 시에는 HTTP 오류에 대한 대기·재시도를 늘렸다. [재개 코드](resume.py)는 같은 실행의 저장된 행동과 계획을 복원해 미완료 요청부터 이어 갔다. [이전 시도 기록](live/interruptions)과 재개 후 행동 순서를 대조해 중복 집계를 막았다.

최종적으로 냉각 5회차 무기억, 세척 3회차 무기억, 후추통 2회차 개입과 4회차 무기억에서 재시도가 소진됐다. 진행 중인 게임은 중단으로, 이후 실행하지 못한 조건은 미실행으로 구분했다. 원본과 같은 공급자를 유지했다. 실행기가 중간 상태를 자동 저장하고 회차별로 재개할 수 있으면 재현 부담이 줄어든다.

[기존 W8 로그 6종](offline/analysis.txt)은 모두 원본 요약과 일치했다. 기본 비교 두 건의 합계는 US$0.66192다. 실행 ID와 부가 반복 표시만 빼고 모든 필드가 일치하는 행을 한 번씩 세면 [160행 중 120행, US$0.94840](offline/costs.json)이다. 이는 공개 로그에 한정한 원본 비용이다.

SWE-Bench 실행기가 참조하는 `followup_swe_pro_v2/run_experiment.py`, 통과한 원본 `episode.json`과 `grade.json`이 PR에 없어 동일 조건으로 새 실행을 하지 않았다. v1 비교 과제 `99029144b5`는 4개 로그 행에 있지만 기본 과제 목록에 없어 그 행들의 이미지와 기억 해시를 목록과 대조할 수 없었다.

### 4.4 원 실험자와의 소통

사용자 승인 한도는 US$10이며 원 실험자와의 사전 협의 여부는 미확인이다. 이번 재현에서 원 실험자에게 별도로 연락하거나 답변을 받은 기록은 없다. 확인할 내용은 W8과 단독 재현기의 조건 순서 차이, 사전 계획만으로 성공한 사례, 공급자 오류 후 재개 절차다.
