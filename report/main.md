# AgentProof Season 13 요약 보고서 — 작성 틀

상태: 개인 보고서를 받는 중입니다. 아래 목차는 결과를 뜻하지 않습니다.
이 문서는 운영진이 씁니다. 개인 보고서 작성은 [작성 안내](README.md)를 따르세요.

## 1. 시즌 개요와 연구 범위

다룬 에이전트·개입·연구 질문의 범위와 주제 그룹(코딩·터미널 하네스, 소형 모델의 격차 메우기, 장기 메모리)을 적습니다.

## 2. 공통 실험 방법

[공통 실험 규칙](../docs/EXPERIMENT_PROTOCOL.md)을 바탕으로 trial·성공률·반복 신뢰성·비용의 정의와,
각 연구가 실제로 쓴 과제·채점·반복 방식을 정리합니다. 개인 보고서는 이 절의 정의를 인용합니다.

## 3. 개별 연구

각 개인 보고서의 `요약` 절을 모아 한 표로 보입니다. 자세한 내용은 개인 보고서를 봅니다.
E00 모의 예시는 연구 결과에 포함하지 않습니다.

| 실험 | 러너 | 개인 보고서 |
| --- | --- | --- |
| E01 · 도구 출력 압축 | seodduu | `report/e01-tool-output-compression.md` |
| E02 · 스킬 적용 전 확인과 완료 전 검증 | hseo1o2 | [e02-skill-precheck.md](e02-skill-precheck.md) |
| E03 · SWE-agent ACI 도구 구성 | muuty | `report/e03-aci-sue.md` |
| E03 · 공통 벤치마크 환경 | DonghoonPark12 | `report/e03-common-benchmark-env.md` |
| E04 · 저비용 모델 Plan 품질과 비용 | daclouds | `report/e04-plan-quality-cost.md` |
| E05 · 메모리 적용 가능성 판단 | hyungsseop | `report/e05-memory-applicability.md` |
| E06 · 도구 오류 피드백과 에이전트 복구 | GEONWOOHONG | `report/e06-tool-feedback-recovery.md` |

## 4. 연구 간 종합

벤치마크 점수를 합산하거나 순위를 매기지 않습니다. 효과가 나타난 조건, 반복 신뢰성과 성공률의 관계,
비용 대비 효과, 공통으로 보인 실패 양상을 종합합니다.

## 5. 교차 재현 종합

`reproductions/`의 REPORT.md를 모아, 무엇이 같은 조건에서 반복됐고 무엇이 안 됐는지,
README만으로 실행이 가능했는지를 정리합니다.

## 6. 한계와 재현 안내

일반화의 범위, 확인하지 못한 사항, 새 기여자의 재현 절차를 적습니다.

## 7. 시즌 회고

운영 방식에서 잘된 점과 다음 시즌에 바꿀 점을 적습니다.
