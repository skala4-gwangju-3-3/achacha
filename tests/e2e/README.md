# 브라우저 E2E

저장소 루트에서 `uv sync`로 서버용 가상환경을 준비한다. Pytest와 Playwright, Chromium이 설치된 파이썬에서 실행한다.

```sh
python -m pytest tests/e2e -m e2e -q
```

`uv run pytest -q`는 E2E를 건너뛴다. 별도의 파이썬을 준비할 경우 `python -m pip install "pytest>=8" "playwright>=1.48"`와 `python -m playwright install chromium`을 실행한다. Playwright가 설치되지 않으면 `-m e2e`를 줘도 건너뛴다.

WebKit이 설치되어 있으면 예시의 콘솔 시험도 돈다(`python -m playwright install webkit`). Playwright 1.61은 WebKit에서 촬영할 때마다 애니메이션 동기화용 `<style>body {}</style>`을 넣어 CSP에 걸린다. 콘솔 시험에서는 촬영하지 않고, 화면 비교용 촬영은 별도로 한다. CSP를 풀거나 오류를 무시하지 않는다.

## 비용과 격리

- 브라우저 문맥, 서버 프로세스, 서버 임시 원고 디렉터리를 시험마다 새로 만든다. 서버는 `127.0.0.1`의 OS 할당 포트(`--port 0`)에서만 열린다. 예시는 `python -m doejipi.server`, 내 원고는 `serve_fake.py`로 띄운다. 시험 뒤 프로세스를 종료한다.
- 두 서버의 환경은 허용 목록으로 만든다. OpenAI 키, 프록시, 부모의 `PYTHONPATH`를 넘기지 않는다. 예시는 저장된 모델 답을 재생하고, 내 원고는 기존 `tests/test_server.py`의 `Both`를 재사용한다. API 응답을 브라우저에서 흉내 내지 않으며 모델 연결만 시험 서버에서 바꾼다.
- 콘솔 오류, 처리되지 않은 예외, 뜻하지 않은 4xx·5xx, 문서의 가로 넘침, 외부 요청을 검사한다. 외부 요청은 Playwright에서 차단한다. 서버 거절을 시험하는 경우에만 해당 `POST /api/runs`의 400 한 건과 그에 딸린 Chromium 네트워크 진단을 허용한다.
- 서버 로그, 받는 파일, 그림은 pytest의 `tmp_path`에 남는다. 실패를 다시 볼 때는 전용 스크래치 디렉터리를 `--basetemp`로 지정한다. pytest가 그 디렉터리를 비우므로 다른 작업 폴더를 지정하지 않는다.

## 요구사항 → 시험

| 번호 | 시험 이름 (`test_` 생략) | 범위 | 결과 |
|---|---|---|---|
| 1 | `home_layout` | 1512×818, 1280×720, 768×1024, 390×844의 시작 요소와 두 데스크톱 크기의 세로 스크롤 | 통과 |
| 2 | `bear_cycles_pauses_and_resumes`, `bear_reduced_motion_does_not_autoplay` | 22초에 여섯 말, 고정 배치, 멈춤 5초, 재개, 움직임 줄이기 | 통과 |
| 3 | `sentence_wrapping` | 1512×818, 1280×720에서 실제 렌더링된 의견과 동의 문장 줄바꿈 | 통과 |
| 4 | `help_esc_restores_focus`, `guide_tabs_steps_and_home_example_keep_their_places`, `guide_in_work_ends_with_close`, `guide_pauses_home_bear_and_lens_until_closed` | 열기·Esc·초점 복귀, 탭·단계의 위치 고정, 예시 시작·닫기, 곰과 돋보기 멈춤 | 통과 |
| 5 | `intake_requires_manuscript_and_consent`, `intake_rejects_non_word_immediately`, `intake_rejects_51mb_on_pick_and_drop` | 원고·동의 누락, TXT/HWP/HWPX/PDF와 51MB 파일 즉시 차단, POST 없음 | 통과 |
| 6 | `keyless_server_offers_example_only` | 키 없이 예시만 가능 | 통과 |
| 7 | `example_replay_timing_and_label` | 첫 승인 전 5초·여섯 의견 20초, 재생 중과 종료 후 예시 표시 | 통과 |
| 8 | `skip_reaches_final_state` | 실제 건너뛰기 요청과 2초 내 완료 | 통과 |
| 9 | `open_each_opinion_and_jump_to_manuscript` | 여섯 카드의 판단과 고친 글·근거 등의 표시 및 원고 스크롤 | 통과 |
| 10 | `example_answer_and_recount` | 승인 대기 수 변화, 준비한 교수님 답, 인원 113과 자동 계산 15.0%, 승인 해제와 재승인 | 통과 |
| 11 | `example_downloads_only_approved_edits` | 두 DOCX 열기, 승인 작성자, 승인한 변경만 적용, 모두 거절하면 원본과 동일 | 통과 |
| 12 | `return_to_start` | 로고·브라우저 뒤로·지우기 취소 및 확인·새로고침 | 통과 |
| 13 | `phone_tabs_approve_and_download`, `phone_touch_targets_at_least_44px` | 390×844의 탭·재생 시간·승인·다운로드(결과를 늦게 보내는 경우 포함), `elementFromPoint`의 실제 터치 폭·높이 | 통과 |
| 14 | `upload_progress_approve_and_download` | 진짜 파일 업로드·진행 글·검토·승인·다운로드 내용, Word 메모 포함 | 통과 |
| 15 | `resume_requires_consent_and_fresh_approval` | 이어하기 파일 받기, 삭제 후 동의 재확인, 의견 복원과 재승인 | 통과 |
| 16 | `server_rejects_document_and_allows_reselection` | 깨진 DOCX·변경 추적·빈 피드백·빈 원고·OLE의 실제 400과 같은 안내, 바른 원고로 다시 시작 | 통과 |
| 17 | `mid_run_model_failure_explains_and_offers_retry` | 일부 의견의 연결 오류 표시·나머지 의견 유지·실제 다시 풀기 요청 | 통과 |
| 18 | `budget_failure_stays_in_header_finish_and_report` | 일부 의견의 예산 오류, 머리글·마무리·수정대조표의 미해결 표시와 까닭 | 통과 |
| 19 | `feedback_counter_and_over_limit_sends_no_post`, `twenty_one_opinions_including_word_comment_stop_before_solving` | 글자 수 표시·POST 0건, 워드 메모를 합쳐 21개면 풀기 전 중단 | 통과 |
| 20 | `no_requested_changes_has_its_own_title_and_returns_to_input`, `split_feedback_card_shows_the_whole_sentence` | 의견이 없을 때 제목·입력 복구, 카드와 상세·마무리에 온전한 문장 | 통과 |

확인은 macOS의 headless Chromium으로 했다. 실제 Word 앱에서 직접 여는 대신 Open XML 문서의 ZIP 무결성과 텍스트, 변경 추적, 수정대조표 행을 검사한다. 실제 모델의 답 품질, Safari 및 실기기 터치는 이 시험 범위가 아니다. 발견했던 흠은 [찾은 흠](찾은_흠.md)에 적었다.
