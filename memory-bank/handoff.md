# 네이버 키워드 발굴 인계

## 2026-12-22 최신 설정과 실연결

- NAVER API HUB 블로그 검색과 네이버 검색광고의 실제 인증 및 읽기 전용 조회가 모두 성공했다. 검색광고는 앱의 연결 확인과 같은 검사로 HTTP 200과 연관 키워드 1건을 확인했다.
- 검색광고 설정은 앱이 `NaverBlogCrawlingByPlayWright/.env`에서 읽었다. 사용 변수는 `NAVER_AD_CUSTOMER_ID`, `NAVER_AD_API_KEY`, `NAVER_AD_SECRET_KEY`다.
- 설정 화면은 현재 사용 중인 API 값을 입력란에 기본 가림으로 채운다. 화면 이동 시 다시 가리며 관련 테스트 35개가 통과했다.

## BL-0002 — NAVER API HUB 전환 마무리

- [0–3] 완료. BL-0001을 기준선으로 보존했다. 현재 HUB 주소·인증, 루트 `.env` 저장, 스타일 워커의 설정 전달과 순위 보존을 [TK-0001](tickets/TK-0001.md) 인수 조건으로 정리했다.
- [4] 키워드 분석과 일반 크롤러는 HUB로 전환됐다. `hub_style`이 스타일 워커를 공용 HUB 검색에 연결하고 실행기가 완전한 인증 정보 묶음을 작업 프로세스에 전달하도록 변경했다.
- 프로젝트 루트 `.env`의 서비스별 완전한 묶음을 우선한다. 저장은 해당 서비스 항목만 바꾸고 파일이 없으면 만든다. 이후 프로세스 환경 또는 크롤러 폴더 `.env`, 호환용 Windows 저장값을 확인한다.
- 실 API 증거는 [루트 인수인계](../handoff/handoff.md)에 기록했다. 앱과 동일한 읽기 전용 HUB 연결 검사에서 HTTP 200과 정상 검색 결과 목록을 확인했다. 앞선 TCP 443 차단은 승인 전 실행 이력이다.
- 당시 검색광고는 모의 검증까지 수행했다. 이후 실제 연결 결과는 위 최신 기록을 참고한다.
- [5-a] 키워드·설정·스타일·대기열 등 9개 파일의 집중 테스트 120개가 6.95초에 통과했다. `git diff --check` 통과. 운영 Python 코드에서 기존 개발자센터 블로그 호출 주소와 이전 설정 도우미를 제거했음을 확인했다. 스타일 회귀에는 원본 검색 순위 보존과 자식 프로세스 키 전달 테스트를 추가했다.
- [5-b] `independent_review`가 세 검색 경로와 변경 diff를 독립 검토했다. 키워드 관련 28개, 스타일 모의 7개가 통과했고 완료를 막는 항목이 없었다. 집중 테스트는 실제 요청 없이 수행했다.
- [6] 전환과 검증 기록을 완료했다. 스타일 파일 쓰기 제한은 해당 파일만 대상으로 승인받아 처리했다.

## BL-0001 기준선과 이전 검증 이력

- [0–3] plan.md와 keyword.html을 기준으로 첫 버전을 API·집계·저장, 설정, 화면·큐로 나눴다. 기존 스타일 UI·큐 기준선 14개가 통과했다.
- [4] 대표어 및 연관어 집계, 기간별 글 수·경쟁률, 필터·정렬, SQLite 저장·삭제, CSV 내보내기, 기존 글쓰기 설정·대기열, 독립 중지와 동시 종료를 구현했다. 유휴 큐 등록은 사용자가 시작한다.
- [4] 초기 버전은 Windows 자격 증명 관리자 저장을 사용했다. 현재 저장 방식은 BL-0002 항목을 참고한다.
- [5-a] 키워드·스타일·대기열·연결 설정 집중 테스트 61개 통과. 확대 회귀 356개 통과, 이미지 프롬프트 5개 실패. 브라우저·외부 프로세스 테스트 파일 3개는 확대 회귀에서 제외했다. git diff --check 통과.
- [5-b] 구현과 분리한 검토에서 찾은 비정상 API 응답, 종료 상태, 저장 및 입력 처리 문제를 수정하고 재검증했다. 이미지 프롬프트 실패 5개는 변경 전 HEAD에서 동일하게 재현됐다.
- [6] 초기 구현과 모의 검증을 완료했다. 당시 두 서비스의 실 연결은 미확인이었다.

## 초기 실 API 시도와 재현 명령

- 지정 크롤러 환경 파일로 읽기 전용 검색 요청을 시도했다. TCP 443 연결이 WinError 10013으로 차단됐다.
- 검색광고에 필요한 NAVER_AD_CUSTOMER_ID, NAVER_AD_API_KEY, NAVER_AD_SECRET_KEY가 지정 파일에 없었다. 실제 Windows 자격 증명 관리자에 쓰는 동작은 가짜 저장소로 테스트했다.
- HUB 블로그 검색의 후속 연결 결과는 위 BL-0002 기록을 참고한다.
- 집중 재현 명령은 QT_QPA_PLATFORM=offscreen을 설정한 뒤 실행한다.

```powershell
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider tests/test_keyword_analysis.py tests/test_keyword_settings.py tests/test_keyword_ui.py tests/test_blog_style_ui.py tests/test_queue_publish_recovery.py tests/test_travel_connect_ui.py tests/test_shopping_shared_session.py
```

[대시보드](dashboard.html) · [인수 조건](plan.md)
