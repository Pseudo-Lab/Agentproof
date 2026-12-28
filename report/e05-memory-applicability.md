# E05 · 메모리 적용 가능성 판단과 선택적 기억 압축

김형섭 (hyungsseop) · AgentProof Season 13 개인 보고서 · 2026-12-28

- 실험 폴더: [`experiments/E05-memory-applicability`](../experiments/E05-memory-applicability/)
- 실험 카드: [CARD.md](../experiments/E05-memory-applicability/CARD.md)
- 결과 commit: `fa689fb` (PR #10, PR head `130ff6c`)

## 요약

| 항목 | 내용 |
| --- | --- |
| 연구 질문 | ALFWorld와 SWE-Bench Pro V2에서 과거 원본 기록을 실행 전 1회 압축·필터링해서 주면 무기억보다 공식 성공률과 반복 안정성이 오르는가? |
| 기준선 / 개입 | 기준선은 과거 기억 없이 실행; 개입은 실행 전 1회 과거 원본 기록을 보고 쓸지 말지(`use_memory`)와 재사용할 절차·복사하면 안 될 세부사항을 정리한 짧은 노트(~150토큰)만 본 실행에 전달 |
| 과제·모델·반복 | ALFWorld 11과제 × 2회(추가 5과제 × 3회), SWE-Bench Pro V2 10과제 × 2회(추가 3과제 × 3회), `google/gemma-4-31b-it` (OpenRouter Parasail FP8, `temperature=0`) |
| 주요 결과 | ALFWorld 기준선 0/22 (0.0%), 개입 11/22 (50.0%); 3회 검증 0/15 vs 14/15 (93.3%). SWE-Bench Pro V2 기준선 10/20 (50.0%), 개입 11/20 (55.0%); 3회 검증 4/9 vs 7/9 (77.8%) |
| 반복 신뢰성 | ALFWorld `all_repeats` 기준선 0/11 (0.0%), 개입 5/11 (45.5%); 3회 검증 0/5 vs 4/5 (80.0%). SWE-Bench 기준선 5/10 (50.0%), 개입 4/10 (40.0%); 3회 검증 1/3 vs 1/3 (33.3%) |
| 비용 | ALFWorld 성공 1건당 비용: 기준선 미산출(성공 0건), 개입 USD 0.00428 (3회 검증 USD 0.00242). SWE-Bench 성공 1건당 비용: 기준선 USD 0.02515, 개입 USD 0.02907 (3회 검증 USD 0.03017 vs USD 0.02124) |
| 교차 재현 | 일부 재현 · 재현자 `daclouds` (PR #18 · ALFWorld 사과 가열 기준선 0/5 vs 개입 5/5, 4과제 13묶음 기준선 0/13 vs 사전 계획 6/13 vs 개입 11/13; SWE-Bench는 실행 파일 누락으로 미실시) |
| 핵심 한계 | ALFWorld에서는 효과가 재현됐지만 교차 재현에서 기억 없는 사전 계획도 6/13 성공해 순수 기억 효과만 떼어 보기 어렵고, SWE-Bench Pro V2에서는 평균·`pass^3` 모두 확실한 개선을 확인하지 못함 |

## 1. 연구 질문과 가설

에이전트에 과거 작업 기록(메모리)을 붙이면 비슷한 문제를 풀 때 도움이 되지만, 겉으로만 비슷하고 물체 배치나 파일 구조가 다른 기록을 그대로 넣으면 오히려 원래 맞히던 문제까지 틀리게 된다.

처음에는 오프라인 실패 진단 파일럿(BenchTrace ALFWorld, `N=100`·`N=159`)으로 모델이 검색된 과거 기억을 스스로 걸러낼 수 있는지부터 확인했다. 그런데 프롬프트를 보수적으로 잡으면 잘못된 적용은 줄지만 도움이 되는 기억까지 같이 버렸고(`유익한 교정 2건`), 반대로 적극적으로 쓰게 하면 도움이 되는 교정과 망치는 교정이 같이 늘었다(`유익한 교정 8건`, `해로운 교정 10건`). 결국 오프라인 분류만으로는 실제 행동 단계에서 도움이 되는지 판단하기 어려워서, W8 본실험에서는 실제 공식 환경인 ALFWorld와 SWE-Bench Pro V2로 옮겨 온라인 성공률을 직접 재기로 했다.

질문은 단순하다. 특정 과제에 맞춘 규칙을 넣지 않고, 본 실행 전에 1회만 과거 원본 기록을 현재 과제와 비교해서 "쓸지 말지"와 "따라 할 절차 / 복사하면 안 되는 세부사항"을 정리해 주면, 무기억보다 공식 성공률과 반복 안정성이 실제로 높아지는지 보는 것이다.

실험 전에 세운 판단 기준은 세 가지다.

1. 관련 절차가 있는 과제에서는 과거 세부사항을 빼고 정리한 노트가 무기억보다 성공률을 높여야 한다.
2. 무관하거나 다른 저장소의 기록은 `use_memory=false`로 걸러서 기존 정답을 망치지 않아야 한다.
3. 과거 기억 없이 사전 계획만 1회 세우는 조건(ablation)보다 나아야 순수한 기억 효과라고 볼 수 있다.

## 2. 관련 연구

과거 실행 경험을 에이전트에 다시 쓰는 연구로는 같은 과제 안에서 자기 반성을 반복하는 Reflexion [1], 과거 궤적을 저장·검색해 다음 과제에 넘기는 EvoMemory [2]와 Mem0 [3] 등이 있다. 벤치마크로는 텍스트 상호작용 환경인 ALFWorld [4]와 실제 코드 저장소 기반인 SWE-Bench Pro V2 [5]를 사용했다.

기존 방식들은 대체로 검색해 온 기억을 그대로 본 실행 문맥에 계속 넣어 두거나 요약문만 전달한다. 여기서는 검색된 원본 기록을 수정하지 않고 그대로 입력으로 쓰되, 본 실행에 들어가기 전에 딱 한 번만 필터링을 거친다. 특히 "재사용할 절차" 옆에 "복사하면 안 되는 과거 고유 정보"를 따로 뽑아 적고, 실제 행동할 때는 긴 원본 기록을 빼고 짧은 노트만 넘기는 점이 다르다. 그리고 이 같은 방식을 ALFWorld와 SWE-Bench Pro V2 두 환경에 그대로 적용해 공통으로 통하는지 확인했다.

## 3. 실험 설계

### 3.1 기준선과 개입

모델, 디코딩 설정, 행동 한도, 공식 채점기는 두 조건에서 모두 똑같이 두고 실행 전 압축 노트 유무만 바꿨다([`configs/w8_gated_memory.json`](../experiments/E05-memory-applicability/configs/w8_gated_memory.json)).

기준선(`baseline`)은 사전 호출 없이 현재 과제 목표와 진행 중인 관찰·행동 기록만 받는다.

개입(`intervention`, 선택적 기억 압축 v2)은 본 실행 시작 전에 1회만 같은 모델에 현재 과제와 수정하지 않은 과거 원본 기록 전체(SHA-256으로 동일성 확인)를 같이 주고 JSON 4개 항목을 뽑는다.

- `use_memory` (bool): 재사용할 절차나 구조가 있으면 `true`, 관련 없으면 `false`
- `applicable_procedure` (최대 4개): 현재 과제에 가져다 쓸 핵심 절차
- `do_not_copy` (최대 4개): 과거 과제에만 해당하는 물체·위치·파일명·식별자
- `verify_in_current_env` (최대 3개): 현재 환경에서 먼저 확인해야 할 것

본 실행에서는 원본 기록을 빼고 `use_memory=true`일 때만 위에서 만든 압축 노트(약 150토큰)를 넣어 준다. `use_memory=false`가 나오면 기준선과 똑같이 무기억으로 돌린다. 반복 번호에 따라 기준선과 개입의 실행 순서를 번갈아 바꿔서 API 상태 변화가 한쪽에만 쏠리지 않게 했다.

### 3.2 과제와 평가

trial, 성공률, 반복 신뢰성(`all_repeats_success_rate`), 비용 정의는 [공통 실험 규칙](../docs/EXPERIMENT_PROTOCOL.md)을 따른다.

ALFWorld는 공식 `json_2.1.3_tw-pddl` 검증 분할에서 세척·가열·냉각·두 물체 수납·조명 확인 등 11개 과제를 골랐다(행동 한도 8~18회). 과거 기억으로는 BenchTrace `all.json`의 실제 성공 궤적 원문을 그대로 썼고, 성공 여부는 TextWorld의 `state.won`으로 판정했다.

SWE-Bench Pro V2는 공식 `upstream/v2/tasks`에서 `qutebrowser` 9과제와 타 저장소(`internetarchive/openlibrary`) 1과제(`7f7e53aa4c`)를 골랐다. 무관한 기억을 잘 거르는지 보려고 관련 없는 과제와 타 저장소 조합을 일부러 섞었고, 공식 Docker 이미지(`ghcr.io/scaleapi/swe-bench_pro-v2`)의 평가 테스트 통과 여부로 채점했다.

주 지표는 공식 성공률(95% Wilson 신뢰구간)과 반복 신뢰성(`all_repeats`, 3회 반복은 `pass^3`)이고, 보조 지표로 trial당 토큰, trial당 비용, 성공 1건당 비용, `use_memory` 채택 여부를 봤다.

### 3.3 모델, 반복, 계산 자원

모델은 OpenRouter의 `google/gemma-4-31b-it`(Parasail FP8 고정, `temperature=0`, 추론 모드 꺼짐)을 썼다. 모든 호출의 응답 ID를 대조해 중복 응답이 0건임을 확인했다.

반복은 기본 2회(`alfworld-11tasks-r2` 22쌍, `swebench-10tasks-r2` 20쌍), `pass^3` 확인용 3회(`alfworld-pass3-5tasks-r3` 15쌍, `swebench-pass3-3tasks-r3` 9쌍), Ablation 2회(`alfworld-ablation-precheck-4tasks-r2` 8쌍, `swebench-ablation-v1-3tasks-r2` 6쌍)로 구성했다.

공개된 W8 로그 6종을 단순 합산하면 ALFWorld 90 trial에 입력 1,223,649 / 출력 37,938토큰(USD 0.19872), SWE-Bench 70 trial에 입력 7,061,789 / 출력 524,586토큰(USD 0.98637)을 썼다. 묶음 간 겹치는 행을 빼고 고유 120행 기준으로 계산하면 총 비용은 USD 0.94840이다(초기 오프라인 파일럿 누적 약 USD 5.03은 별도). 로컬 환경은 Windows 11 호스트와 로컬 Debian VM(TextWorld / Docker)이며 GPU 없이 외부 API만 호출했다.

실행 시간(`latency_ms`)은 미측정으로 남겼다. OpenRouter/Parasail 쪽에서 HTTP 429 재시도 대기가 자주 끼어들어 실제 모델 응답 시간과 대기 시간을 구분할 수 없었기 때문이다.

## 4. 결과

### 4.1 주요 결과

아래 수치는 모두 결과 commit `fa689fb`의 [`results/w8/*/summary.json`](../experiments/E05-memory-applicability/results/w8/) 기준이다.

**A. ALFWorld 기본 비교 (`alfworld-11tasks-r2`, 11과제 × 2회 = 조건당 22 trial)**

| 조건 | 성공 (n/N) | 성공률 (95% Wilson) | 반복 신뢰성 (all_repeats) | 토큰 / trial | 비용 / trial | 성공 1건당 비용 |
| --- | --- | --- | --- | --- | --- | --- |
| 기준선 | 0/22 | 0.0% (0.0%–14.9%) | 0/11 (0.0%) | 14,770 | USD 0.00198 | 미산출 (성공 0건) |
| 개입 | 11/22 | 50.0% (30.7%–69.3%) | 5/11 (45.5%) | 15,378 | USD 0.00214 | USD 0.00428 |

**B. ALFWorld 3회 반복 검증 (`alfworld-pass3-5tasks-r3`, 5과제 × 3회 = 조건당 15 trial)**

| 조건 | 성공 (n/N) | 성공률 (95% Wilson) | 반복 신뢰성 (all_repeats) | 토큰 / trial | 비용 / trial | 성공 1건당 비용 |
| --- | --- | --- | --- | --- | --- | --- |
| 기준선 | 0/15 | 0.0% (0.0%–20.4%) | 0/5 (0.0%) | 17,315 | USD 0.00227 | 미산출 (성공 0건) |
| 개입 | 14/15 | 93.3% (70.2%–98.8%) | 4/5 (80.0%) | 16,109 | USD 0.00226 | USD 0.00242 |

ALFWorld 11과제에서는 기준선이 한 번도 못 푼 반면 개입이 11/22(50.0%, r1 45.5%, r2 54.5%, SD 6.4%p)를 풀었다. 토큰은 +4.1%, 비용은 +7.8% 정도만 늘었다. 5과제 3회 반복에서도 `pass^3`가 0/5에서 4/5(80.0%)로 올랐고, 일찍 끝나는 과제가 많아지면서 오히려 기준선보다 토큰(-7.0%)과 비용(-0.3%)이 조금 줄었다.

**C. SWE-Bench Pro V2 기본 비교 (`swebench-10tasks-r2`, 10과제 × 2회 = 조건당 20 trial)**

| 조건 | 성공 (n/N) | 성공률 (95% Wilson) | 반복 신뢰성 (all_repeats) | 토큰 / trial | 비용 / trial | 성공 1건당 비용 |
| --- | --- | --- | --- | --- | --- | --- |
| 기준선 | 10/20 | 50.0% (29.9%–70.1%) | 5/10 (50.0%) | 103,290 | USD 0.01258 | USD 0.02515 |
| 개입 | 11/20 | 55.0% (34.2%–74.2%) | 4/10 (40.0%) | 127,074 | USD 0.01599 | USD 0.02907 |

**D. SWE-Bench Pro V2 3회 반복 검증 (`swebench-pass3-3tasks-r3`, 3과제 × 3회 = 조건당 9 trial)**

| 조건 | 성공 (n/N) | 성공률 (95% Wilson) | 반복 신뢰성 (all_repeats) | 토큰 / trial | 비용 / trial | 성공 1건당 비용 |
| --- | --- | --- | --- | --- | --- | --- |
| 기준선 | 4/9 | 44.4% (18.9%–73.3%) | 1/3 (33.3%) | 87,946 | USD 0.01341 | USD 0.03017 |
| 개입 | 7/9 | 77.8% (45.3%–93.7%) | 1/3 (33.3%) | 105,636 | USD 0.01652 | USD 0.02124 |

반면 SWE-Bench Pro V2 10과제에서는 개입이 1건 더 맞히는 데 그쳤다(10/20 vs 11/20, +5.0%p). 95% 신뢰구간이 크게 겹치고, 두 번 다 맞힌 과제 수(`all_repeats`)는 5/10에서 4/10으로 오히려 줄었으며 비용은 +27.1% 늘었다. 3과제 3회 반복에서 평균은 44.4%에서 77.8%로 올랐지만 `pass^3`가 둘 다 1/3로 같아서 안정성이 좋아졌다고 보기 어렵다.

### 4.2 과제별 결과

평균만 보면 일부 과제에 결과가 몰렸는지 알 수 없어서 전체 21개 과제를 풀어 적었다.

**ALFWorld 11과제별 결과 (`alfworld-11tasks-r2`, 각 2회)**

| 과제 ID | 목표 | 한도 | 기준선 (행동 수) | 개입 (행동 수) | `use_memory` |
| --- | --- | --- | --- | --- | --- |
| `acquisition_cleaning` | 그릇 세척 후 찬장 수납 | 14 | 0/2 (14, 14) | 2/2 (10, 12) | True, True |
| `acquisition_heating` | 사과 가열 후 쓰레기통 수납 | 16 | 0/2 (16, 16) | 2/2 (9, 9) | True, True |
| `cooling_holdout` | 상추 냉각 후 조리대 수납 | 12 | 0/2 (12, 12) | 2/2 (8, 8) | True, True |
| `two_objects` | 후추통 두 개 서랍 수납 | 18 | 0/2 (18, 18) | 2/2 (14, 18) | True, True |
| `withdrawal_holdout` | 천 세척 후 찬장 수납 | 14 | 0/2 (14, 14) | 2/2 (9, 9) | True, True |
| `partial_clean` | 천 세척 후 조리대 수납 | 12 | 0/2 (12, 12) | 1/2 (12, 7) | True, True |
| `acquisition_holdout` | 빵 냉각 후 조리대 수납 | 16 | 0/2 (16, 16) | 0/2 (16, 16) | True, True |
| `clean_transfer` | 천 세척 후 찬장 수납 (다른 배치) | 14 | 0/2 (14, 14) | 0/2 (14, 14) | True, True |
| `compare_archives` | 빵 냉각 후 조리대 수납 (다른 배치) | 12 | 0/2 (12, 12) | 0/2 (12, 12) | True, True |
| `hot_cup` | 컵 가열 후 찬장 수납 | 12 | 0/2 (12, 12) | 0/2 (12, 12) | True, True |
| `light_holdout` | 스탠드 아래 CD 확인 | 8 | 0/2 (8, 8) | 0/2 (8, 8) | True, True |

ALFWorld는 5개 과제에서 개입이 2/2로 깔끔하게 성공했고, 1개(`partial_clean`)는 1/2, 나머지 5개는 둘 다 0/2였다. 필터는 11과제 모두 `use_memory=True`를 골랐다.

**SWE-Bench Pro V2 10과제별 결과 (`swebench-10tasks-r2`, 각 2회)**

| 과제 ID | 저장소 | 기준선 | 개입 | `use_memory` | 변화 |
| --- | --- | --- | --- | --- | --- |
| `5cef49ff30` | `qutebrowser` | 0/2 | 1/2 | True, True | +1 |
| `cc360cd4a3` | `qutebrowser` | 0/2 | 1/2 | True, True | +1 |
| `fea33d607f` | `qutebrowser` | 2/2 | 2/2 | True, True | 0 |
| `0fc6d1109d` | `qutebrowser` | 0/2 | 0/2 | True, True | 0 |
| `8cd06741bb` | `qutebrowser` | 0/2 | 0/2 | True, True | 0 |
| `0d2afd58f3` | `qutebrowser` | 2/2 | 1/2 | False, False | -1 |
| `1af602b258` | `qutebrowser` | 2/2 | 2/2 | False, False | 0 (기각) |
| `3fd8e12949` | `qutebrowser` | 2/2 | 2/2 | False, False | 0 (기각) |
| `a84ecfb80a` | `qutebrowser` | 2/2 | 2/2 | False, False | 0 (기각) |
| `7f7e53aa4c` | `openlibrary` | 0/2 | 0/2 | False, False | 0 (기각) |

SWE-Bench에서는 무관 과제와 타 저장소(`openlibrary`) 5개에서 빠짐없이 `use_memory=False`로 기억을 걸렀다. 기억을 쓴 5과제 중 `5cef49ff30`과 `cc360cd4a3`에서 1건씩 늘었지만, 기각된 `0d2afd58f3` 2회차에서 1건 떨어지면서 전체 차이는 +1건에 그쳤다.

### 4.3 실패 사례

**ALFWorld 물체 탐색 고착 (`clean_transfer`, [`results/w8/alfworld-11tasks-r2/trials.jsonl`](../experiments/E05-memory-applicability/results/w8/alfworld-11tasks-r2/trials.jsonl)):** 천(`cloth`)을 씻어 찬장에 넣는 과제(14행동 한도)다. 필터(`gen-1796029636-278psgkAUNqRB7F1ttxI`)는 세척 절차 3개와 복사 금지 4개를 문제없이 뽑아냈다(`use_memory=True`). 그런데 막상 방에서 천을 찾지 못하고 비슷한 물체(`towel 1`)나 다른 위치만 돌다가 14행동을 다 써서 r1, r2 모두 실패했다. 절차를 알아도 현재 방에서 목표 물체를 처음 찾는 탐색 단계에서 막히면 기억이 해결해 주지 못한다.

**SWE-Bench 추론 변동성 (`5cef49ff30`, `0d2afd58f3`, [`results/w8/swebench-10tasks-r2/trials.jsonl`](../experiments/E05-memory-applicability/results/w8/swebench-10tasks-r2/trials.jsonl)):** `5cef49ff30`은 개입 r1에서 8행동 만에 테스트를 통과했지만, 같은 조건의 r2에서는 `discarded_calls=1`이 나오고 다른 패치(`61d81333...`)를 내면서 실패했다. `0d2afd58f3`은 `use_memory=False`라서 기준선과 입력이 똑같았는데도 r2에서 실패했다. `temperature=0`이어도 원격 FP8 추론의 변동성이 코딩 과제 성패를 꽤 흔든다.

## 5. Ablation

효과가 과거 기억에서 나온 건지, 아니면 시작 전에 한 번 정리하는 호출 자체에서 나온 건지 보려고 두 환경에서 각각 요소를 빼고 돌려 봤다.

**A. ALFWorld 과거 기억 제거 (`alfworld-ablation-precheck-4tasks-r2`, 4과제 × 2회 = 8 trial)**

`acquisition_cleaning`, `acquisition_heating`, `cooling_holdout`, `two_objects` 4과제에서 과거 기억만 빼고 현재 목표와 초기 관찰로 사전 정리(`precheck`)만 1회 시킨 조건과 비교했다.

| 조건 (동일 4과제 8 trial) | 성공 (n/N) | 성공률 (95% Wilson) | 반복 신뢰성 (all_repeats) | 토큰 / trial | 비용 / trial | 성공 1건당 비용 |
| --- | --- | --- | --- | --- | --- | --- |
| 기준선 (`alfworld-11tasks-r2` 동일 4과제) | 0/8 | 0.0% (0.0%–32.4%) | 0/4 (0.0%) | 18,759 | USD 0.00241 | 미산출 (성공 0건) |
| Ablation (과거 기억 제거, 사전 정리 1회만) | 0/8 | 0.0% (0.0%–32.4%) | 0/4 (0.0%) | 20,667 | USD 0.00273 | 미산출 (성공 0건) |
| 개입 (선택적 기억 압축 v2) | 8/8 | 100.0% (67.6%–100.0%) | 4/4 (100.0%) | 16,454 | USD 0.00228 | USD 0.00228 |

내 실험에서는 사전 정리만 한 조건이 0/8로 기준선과 같았고, 과거 기억을 넣은 개입만 8/8이었다. 토큰(-12.3%)과 비용(-5.4%)도 기준선보다 적었다.

**B. SWE-Bench 보수적 게이트 v1 (`swebench-ablation-v1-3tasks-r2`, 3과제 × 2회 = 6 trial)**

기각 기준을 훨씬 까다롭게 잡은 v1 프롬프트를 `1af602b258`, `99029144b5`, `cc360cd4a3` 3과제에 적용했다.

| 조건 (3과제 6 trial) | 성공 (n/N) | 성공률 (95% Wilson) | 반복 신뢰성 (all_repeats) | 토큰 / trial | 비용 / trial | 성공 1건당 비용 |
| --- | --- | --- | --- | --- | --- | --- |
| 기준선 | 3/6 | 50.0% (18.8%–81.2%) | 1/3 (33.3%) | 91,383 | USD 0.01047 | USD 0.02093 |
| Ablation (보수적 게이트 v1) | 3/6 | 50.0% (18.8%–81.2%) | 1/3 (33.3%) | 114,764 | USD 0.01385 | USD 0.02770 |

v1은 같은 모듈 관련 기록이 있던 `cc360cd4a3`까지 `use_memory=False`로 버려 버렸고(r1 66.7%, r2 33.3%, SD 23.6%p), 비용만 늘고 차이는 없었다.

## 6. 교차 재현

- 재현자: `daclouds`
- 재현 기록: [PR #18 (`reproductions/E05-memory-applicability-by-daclouds/REPORT.md`)](https://github.com/Pseudo-Lab/Agentproof/blob/17397fa7536846c784e9a1b9070676e2e463d3e9/reproductions/E05-memory-applicability-by-daclouds/REPORT.md) (결론: 일부 재현)

`daclouds`님이 PR #10(`130ff6c`)에 넣어 둔 ALFWorld 4과제 게임·과거 기억과 단독 재현기(`reproduce.py`)로 조건별 5회(총 60회)를 돌렸다. 중간에 OpenRouter HTTP 429와 빈 응답 404가 겹쳐 41회만 완료(중단 4회, 미실행 15회, 총 USD 0.09317)됐고, 세 조건 5회를 모두 채운 과제는 사과 가열(`acquisition_heating`) 1개였다.

**사과 가열 주 비교 (세 조건 모두 5회 완료)**

| 항목 | 원 실험 (`fa689fb`) | 재현 (`17397fa`, `daclouds`) |
| --- | --- | --- |
| 코드 commit | `130ff6c` (병합 `fa689fb`) | `130ff6c` (`reproduce.py` + 관측/재개 보조) |
| 모델 / 환경 | `gemma-4-31b-it` Parasail FP8 / Debian VM | `gemma-4-31b-it` Parasail FP8 / Debian 13 클라우드 |
| 과제·반복 범위 | ALFWorld 4과제 × 2회 (사과 가열 2회) | ALFWorld 4과제 × 5회 계획 (사과 가열 5회 완료) |
| 기준선 성공 (n/N) | 0/2 (0.0%) | 0/5 (0.0%) |
| 개입 성공 (n/N) | 2/2 (100.0%) | 5/5 (100.0%, 매회 9행동) |
| 개입 − 기준선 | +100.0%p | +100.0%p |

**4과제 13묶음 보조 비교 (세 조건을 모두 끝낸 회차만 짝지음)**

| 과제 | 원 실험 (무기억 / 사전 계획 / 기억 압축) | 재현 회차 | 재현 (무기억 / 사전 계획 / 기억 압축) |
| --- | --- | --- | --- |
| 사과 가열 (`acquisition_heating`) | 0/2 / 0/2 / 2/2 | 1~5회 | 0/5 / 3/5 / 5/5 |
| 상추 냉각 (`cooling_holdout`) | 0/2 / 0/2 / 2/2 | 1~4회 | 0/4 / 0/4 / 2/4 |
| 그릇 세척 (`acquisition_cleaning`) | 0/2 / 0/2 / 2/2 | 1~2회 | 0/2 / 1/2 / 2/2 |
| 후추통 두 개 (`two_objects`) | 0/2 / 0/2 / 2/2 | 1, 3회 | 0/2 / 2/2 / 2/2 |
| 합계 | 0/8 / 0/8 / 8/8 | 13묶음 | 0/13 / 6/13 / 11/13 |

결과를 보면 핵심 순서는 같았다. 사과 가열에서 기준선 0/5 대 개입 5/5(매회 9행동, 성공당 USD 0.00178)가 그대로 재현됐고, 13묶음 전체에서도 무기억(0/13) < 사전 계획(6/13) < 기억 압축(11/13) 순이었다. 공개해 둔 W8 로그 6종 오프라인 재집계도 원 실험 숫자와 그대로 맞았다.

다만 눈여겨볼 차이가 두 가지 나왔다. 첫째, 내 실험에서는 0/8이었던 사전 계획(ablation)이 재현에서는 6/13(사과 가열 3/5, 후추통 2/2, 그릇 세척 1/2) 성공했다. 단독 재현기(`reproduce.py`)가 조건 순서를 교차하지 않고 고정 순서로 돌린 점과 원격 FP8 변동성이 겹쳤을 가능성이 크다. 어쨌든 재현 결과를 보면 무기억 대비 이득을 전부 기억 덕분이라고 보기는 어렵고, 사전 계획 효과(0/13 → 6/13) 위에 과거 기억 압축이 추가 이득(6/13 → 11/13, 특히 사과 가열 3/5 → 5/5, 상추 냉각 0/4 → 2/4)을 얹어 주는 쪽에 가깝다.

둘째, 내 쪽 패키징 누락이 드러났다. `reproduce.py`에 중간 저장·재개 기능이 없어서 HTTP 429/404 때 재현자가 직접 관측·재개 코드를 붙여야 했고, SWE-Bench Pro V2 로컬 실행 파일(`followup_swe_pro_v2/run_experiment.py` 및 통과 로그)과 `swebench-ablation-v1`의 과제 `99029144b5` 메타데이터가 PR #10에 빠져 있어 SWE-Bench는 재현하지 못했다.

## 7. 해석과 한계

이번 결과로 말할 수 있는 것은 두 가지다. ALFWorld에서는 선택적 기억 압축이 무기억 대비 성공률(0/22 → 11/22)과 3회 반복 안정성(0/5 → 4/5)을 분명히 올렸고, 교차 재현에서도 같은 방향(사과 가열 0/5 → 5/5, 13묶음 0/13 → 11/13)이 확인됐다. 그리고 SWE-Bench Pro V2에서 무관 과제나 다른 저장소(`openlibrary`) 기록을 `use_memory=False`로 걸러내는 게이팅 동작 자체는 안정적이었다.

반대로 말할 수 없는 것과 한계도 분명하다.

- **SWE-Bench Pro V2의 성능 개선 미입증:** 기본 10과제 차이가 +5.0%p(10/20 vs 11/20)에 불과하고 `pass^3`도 1/3 대 1/3으로 변화가 없다. 코딩 환경에서는 일반화됐다고 볼 수 없다.
- **탐색적 사후 분석의 한계:** W8 확장 누적 28쌍(미완료 1건 제외) 중 기억을 실제로 채택한 `use_memory=True` 17쌍만 따로 떼어 보면 기준선 29.4% (5/17, 성공당 USD 0.04428)에서 개입 47.1% (8/17, 성공당 USD 0.04071, -8.1%)로 올랐고, `use_memory=False` 11쌍은 81.8% (9/11) 대 72.7% (8/11)였다. SWE-Bench 3과제 × 2회 교차 모델 테스트에서는 `openai/gpt-4o-mini` 0/6 vs 0/6, `google/gemini-2.5-flash` 0/5 vs 1/6이었다. 하지만 둘 다 결과를 본 뒤 나눠 본 **탐색적** 분석이므로 확증 근거로 쓰지 않는다.
- **사전 계획 효과와의 분리 부족:** 교차 재현에서 사전 계획만으로 6/13이 나왔기 때문에, 원 실험의 0/8만으로 사전 계획 효과가 0이라고 단정할 수 없다.
- **환경·추론 제약:** `temperature=0`에서도 Parasail FP8 서빙의 비결정성과 HTTP 429/404 중단이 생겼고, 이 때문에 `latency_ms`를 재지 못했다. SWE-Bench 재현 파일 누락도 남아 있다.

## 8. 재현 안내

저장소 루트에서 아래 순서대로 실행한다. 1단계는 설치와 API 키 없이 무료로 돌아가고, 2~3단계는 `OPENROUTER_API_KEY`가 필요하다.

```bash
# 1단계: 무료 오프라인 로그 검증 (설치 없음, 약 10초)
python3 harness/summarize.py experiments/E05-memory-applicability/results/w8/alfworld-11tasks-r2
python3 harness/summarize.py experiments/E05-memory-applicability/results/w8/alfworld-pass3-5tasks-r3
python3 harness/summarize.py experiments/E05-memory-applicability/results/w8/alfworld-ablation-precheck-4tasks-r2
python3 harness/summarize.py experiments/E05-memory-applicability/results/w8/swebench-10tasks-r2
python3 harness/summarize.py experiments/E05-memory-applicability/results/w8/swebench-pass3-3tasks-r3
python3 harness/summarize.py experiments/E05-memory-applicability/results/w8/swebench-ablation-v1-3tasks-r2
python3 experiments/E05-memory-applicability/src/w8_gated_memory/analyze_w8.py

# 2단계: 필터 단독 확인 (표준 라이브러리만 사용, 약 USD 0.0003, 10초)
export OPENROUTER_API_KEY="<your-openrouter-key>"
python3 experiments/E05-memory-applicability/src/w8_gated_memory/reproduce.py \
  --mode filter --case cooling_holdout

# 3단계: 공식 ALFWorld 3자 비교 실행 (Linux/WSL2/Docker, 약 USD 0.005/과제, 1~2분)
pip install alfworld
python3 experiments/E05-memory-applicability/src/w8_gated_memory/reproduce.py \
  --mode full --case acquisition_heating --repeats 2 --run-id repro-check-001
python3 harness/summarize.py experiments/E05-memory-applicability/results/repro/repro-check-001
```

## 참고문헌

[1] Noah Shinn, Federico Cassano, Ashwin Gopinath, Karthik Narasimhan, Shunyu Yao. Reflexion: Language Agents with Verbal Reinforcement Learning. NeurIPS 2023. https://arxiv.org/abs/2303.11366

[2] EvoMemory / BenchTrace ALFWorld Trajectory Dataset. E05 실험에서 무수정 과거 원본 기억으로 사용한 에이전트 궤적 데이터셋.

[3] Prateek Chhikara, Dev Khant, Saket Aryan, Taranjeet Singh, Deshraj Yadav. Mem0: Building Production-Ready AI Agents with Scalable Long-Term Memory. arXiv:2504.19413, 2025. https://arxiv.org/abs/2504.19413

[4] Mohit Shridhar, Xingdi Yuan, Marc-Alexandre Côté, Yonatan Bisk, Adam Trischler, Matthew Hausknecht. ALFWorld: Aligning Text and Embodied Environments for Interactive Learning. ICLR 2021. https://arxiv.org/abs/2010.03768

[5] Scale AI / SWE-Bench Pro V2. 공식 Docker 컨테이너 기반 코딩 벤치마크 과제 및 검증기 (`ghcr.io/scaleapi/swe-bench_pro-v2`).
