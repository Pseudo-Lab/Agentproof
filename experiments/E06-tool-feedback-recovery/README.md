# ToolSandbox 오류 복구 파일럿

## 공개 로그 확인

레포 루트에서 Python 3.10 이상으로 실행합니다.

```bash
python3 harness/summarize.py experiments/E06-tool-feedback-recovery/results/pilot/qwen3_4b_14b_controlled_v2
```

검증에는 모델, GPU, API 키가 필요 없습니다. 로그의 태스크 키는 모델과 ToolSandbox 케이스를 묶습니다. 공통 요약의 48개 태스크 키는 두 모델에서 실행한 원래 태스크 24개에 대응하며, 모델별 성공률은 [카드](CARD.md)에 따로 표시합니다. 원본의 `results/main`에서 내보낸 탐색 실행을 제출 단계에 맞춰 `results/pilot`에 기록했습니다.

## GPU에서 실험 실행

1. [실행 노트북](src/ToolSandbox_Controlled_Fault_Injection.ipynb)을 Colab에서 열고 GPU 런타임을 선택합니다. 원본은 Tesla T4에서 실행했습니다.
2. 위에서부터 실행해 실행기 의존성을 설치하고 고정 ToolSandbox commit과 모델 revision을 불러옵니다. 모델 revision과 실제 의존성은 [공통 설정](configs/shared.json)에서 확인할 수 있습니다. 모델 로드는 Hugging Face 공개 체크포인트를 사용하며 별도 API 키는 필요하지 않습니다.
3. 통제 오류 수집 및 검증 셀을 실행한 뒤 세 오류 유형에서 각각 8개가 확보됐는지 확인합니다. 공개 [태스크 목록](data/tasks.json)의 케이스 ID 및 체크섬과 비교할 수 있습니다.
4. 모델별 두 실행 셀을 실행하고 진행 셀에서 완료 수를 확인합니다. 마지막 셀에서 결과 ZIP을 다운로드합니다. 작은 실행을 할 때는 `RUN_SMOKE = True`를 활성화하고 두 모델의 전체 실행 셀을 건너뜁니다. 모델·도구 실행 루프 기준 원본 288회는 약 30분이며 준비와 채점 시간이 추가됩니다. Colab 연산 비용은 환경에 따라 다릅니다.

원본 노트북의 소스 셀을 유지하고 셀 출력과 실행 메타데이터를 지웠습니다. 공개 패키지에는 시도별 성공·채점 수치·토큰·시간·피드백 해시가 들어 있습니다. 원문 대화, 도구 인자·결과, 로컬 환경 로그와 상태 스냅샷은 원본 ZIP에만 있습니다. 독립 보고용 결과나 정확한 상태 재현용 스냅샷이 필요한 경우 담당자에게 공개 범위를 확인해 주세요.
