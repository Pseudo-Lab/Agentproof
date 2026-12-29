# 교차 재현

다른 러너의 실험을 그 실험의 README만 보고 다시 실행해, 같은 조건에서 결과가 반복되는지 확인합니다.
점수가 같아야 하는 것은 아니며, 차이와 그 원인을 기록하는 것이 목적입니다.

## 제출

- 위치: `reproductions/<experiment-id>-by-<runner-id>/`
  - `<experiment-id>`는 실험 폴더 이름, `<runner-id>`는 재현자의 GitHub ID입니다. 예: `E03-aci-sue-by-hseo1o2`
- 파일: `REPORT.md`([템플릿](../templates/reproduction/REPORT.md)), 사용한 설정, 공개 가능한 로그와 `trials.jsonl`·`summary.json`
- PR 제목: `[E01][reproduction] by <runner-id>`

REPORT에는 재현자, 원본 실험 commit, 내 실행 코드 commit, 환경·모델 차이,
실행·분석 명령, 원본/재현 결과, 차이와 한계를 적으세요.

## 최소 범위

- 원 실험과 같은 모델·설정으로 실행합니다. 바꾼 것이 있으면 모두 적습니다.
- 기준선과 개입을 각각 5회 이상 반복합니다. 과제는 원 실험의 일부만 골라도 되며, 고른 기준을 적습니다.
- 유료 API 비용 상한은 원 실험자와 미리 합의합니다.

## 원칙

- 원 실험자 본인은 자기 실험을 교차 재현할 수 없습니다.
- 원본 결과를 복사한 것은 교차 재현으로 세지 않습니다.
- 재현되지 않음, 실행 불가도 유효한 결과입니다. 시도한 내용과 막힌 원인을 적고, 원 실험자에게 알린 뒤 받은 답을 보고서에 남깁니다.
- README에 없는 절차가 필요했다면 그 절차를 적습니다. 원 실험자는 README를 고쳐 다음 사람이 막히지 않게 합니다.

## 결과가 쓰이는 곳

- 원 실험자의 개인 보고서 `교차 재현` 절 ([개인 보고서 템플릿](../templates/report/INDIVIDUAL_REPORT.md))
- 요약 보고서의 교차 재현 종합 ([`report/main.md`](../report/main.md))
