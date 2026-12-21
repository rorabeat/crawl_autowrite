# 네이버 블로그 자동 작성 오케스트레이터

이미지·키워드·코멘트 입력 한 번으로 크롤링 → AI 글 생성 → 네이버 블로그 발행까지
순차 자동화하는 Python 데스크톱 GUI 오케스트레이터.

기존에 독립적으로 존재하던 3개의 도구(`NaverBlogCrawlingByPlayWright`, `codex exec`,
`source/NaverAutoWrite`)를 하나의 GUI에서 서브프로세스로 순서대로 호출한다. 자세한 요구사항은
`docs/PRD.md`, 구현 계획은 `docs/ROADMAP.md`를 참고한다.

## 기술 스택

- Python + [PySide6](https://doc.qt.io/qtforpython/)(GUI 프레임워크 — 선정 근거는 `docs/PRD.md` 7절 참조)
- 웹 프레임워크·데이터베이스·REST/GraphQL API 서버는 사용하지 않는다(순수 데스크톱 앱)
- 테스트: `pytest` + `pytest-qt`

## 설치

```bash
pip install -r requirements.txt
```

## 실행

```bash
python app.py
```

## 스타일 분석 멀티작업

1. **스타일 분석 멀티작업** 탭에서 **새 태스크**를 눌러 키워드와 필요한 추가 요청을 입력하고 Codex 모델과 발행 계정을 선택한다. 검색 글 수는 기본 3건이며 변경할 수 있다.
2. 태스크를 저장한 뒤 **대기열에 추가** 또는 **전체 대기열에 추가**를 누른다. 여러 키워드는 일괄 생성할 수 있고, 저장된 태스크는 편집·삭제·순서 변경할 수 있다. 기존 멀티 작업과 같은 대기열에서 순서대로 실행된다.
3. 검색 결과 중 첫 네이버 블로그 글의 말투·본문 분량·사진 수를 분석해 작업별 `AGENTS.md`를 만든다. 새 글은 방문 전 조사 관점으로 작성하며 원문 문장을 복제하지 않도록 검증한다. 본문 분량은 기준 글의 ±10%를 목표로 하고, 사진 수는 기준 글에 맞추되 최대 15장이다(기준 사진이 없으면 0장). 첫 글을 분석할 수 없으면 중단한다. 이미지 생성 지원을 위해 Codex만 선택할 수 있다.
4. 생성 결과가 검증을 통과하면 네이버 블로그에 **임시저장**한다. 네이버에서 내용을 직접 확인한 뒤 발행한다. 검증 실패 또는 취소 시 임시저장하지 않는다.

작업 정의는 `source/style_multitask/style_tasks.json`에 저장된다. 실행 산출물은 저장소의 `source/style_multitask/runs/<날짜시간>_<ID>/` 아래에 있으며, 작업별 `AGENTS.md`, 검색 결과와 `source_manifest.json`, 생성 시도(`attempts/`), 최종 Markdown·`images/`, `result.json`을 확인할 수 있다. 생성에 실패하면 최종 산출물은 없을 수 있다. 실제 AI 이미지 생성과 네이버 임시저장까지의 전체 흐름은 아직 라이브 검증하지 않았다.

## 테스트

```bash
pytest tests/
```

Windows에서 GUI 없이(헤드리스) 테스트를 실행하려면 `QT_QPA_PLATFORM=offscreen` 환경변수를
설정한다.

## 구조

| 모듈 | 역할 |
|---|---|
| `app.py` | GUI 진입점, 4탭(입력/AGENTS.md 편집/실행·로그/결과) 구성 |
| `pipeline.py` | 크롤링→AI 생성→발행 오케스트레이션, `PipelineContext` 데이터 모델 |
| `agents_editor.py` | `PostResult/AGENTS.md` 조회/편집(내용 자체는 재구성하지 않음) |
| `image_input.py` | 이미지 드래그 앤 드롭/썸네일 뷰어 |
| `subprocess_runner.py` | 3개 외부 프로그램 공통 서브프로세스 실행기(UTF-8 스트리밍, 타임아웃 처리) |
| `config.py` | 3개 서브 프로젝트 CLI 계약, 인터프리터 경로 설정, PostResult 폴더 규칙 |

3개 기존 서브 프로젝트(`NaverBlogCrawlingByPlayWright/`, `source/NaverAutoWrite/`, `PostResult/AGENTS.md`)는
독립된 완성 프로그램이며 이 오케스트레이터가 코드를 직접 수정하거나 import하지 않고
서브프로세스로만 호출한다.

## 설정값 (잠정값 — 필요 시 조정)

`config.py`에 있는 아래 값들은 실측 근거 없이 정한 잠정값이다. 실제 사용 패턴에 맞춰
`config.py`에서 직접 조정한다.

- `CRAWLER_COUNT_DEFAULT`(현재 3, 사용자 확정값): 크롤링 개수 기본값
- `PROMPT_MAX_CHARS`(현재 20000): `codex exec` 프롬프트에 결합하는 크롤링 결과 텍스트의 문자 수 상한(`docs/PRD.md` 7절 M-2 참조)
- `DEFAULT_INTERPRETER_CONFIG`(현재 각각 `"python"`): 크롤링/발행 서브프로세스를 실행할 파이썬 인터프리터 경로. 각 서브 프로젝트가 독립 `.venv`를 쓰는 환경이라면 해당 `.venv`의 `python.exe` 절대경로로 교체한다.

`subprocess_runner.run()`은 `timeout`(초) 인자를 받으므로, 서브프로세스별 타임아웃이
필요하면 호출부에서 지정한다(현재 파이프라인 함수들은 무제한 대기가 기본값).

## 공통 글쓰기 지침

**AGENTS.md 편집** 탭에서 **공통 필수 지침 (common_agents.md)**을 골라 모든 글쓰기에 적용할 규칙을 저장합니다. 실행할 때마다 기본·선택·작업별 작성 지침에 공통 파일을 함께 전달합니다. 선택한 지침과 충돌하면 공통 지침을 우선합니다. 배포본에도 `agents/common/common_agents.md`를 포함합니다.

해시태그 개수와 줄 배치, 마크다운 표 사용 기준과 문법은 공통 파일에서 편집합니다. 구매 전 후기조사의 표 개수 제한처럼 해당 글에만 필요한 조건은 각 프리셋에 둡니다.

## 이미지 프롬프트

**이미지 프롬프트 편집** 탭에서 기본값 `image_agents_default.md`를 수정하거나 새 프롬프트 파일을 만들 수 있습니다.
일반 글쓰기의 **입력** 탭, 일반 작업 편집, 쇼핑 커넥트의 **본문 이미지 가공·생성**에서 사용할 파일을 선택합니다.
기본값과 `image_agent_real.md`는 사용자 첨부 또는 공개 원문에서 확인한 실제 사진을 프로그램이 정사각형으로 잘라 글에 넣습니다. 글과 함께 작성할 때와 **이미지 생성만 실행** 모두 같은 방식입니다. 원본을 확보하지 못한 장면은 건너뛰며, 작업 폴더 `output/`에 출처와 누락 이유를 남깁니다.
Codex에서 별도의 사용자 프롬프트를 선택하면 기존 `imagegen` 흐름을 사용합니다. 프롬프트의 두 제목으로 실행별 지침을 나눌 수 있으며 `{작업_지시}`에 앱의 실행 지시가 들어갑니다.

## 배포 방식 (PyInstaller onefile)

```bash
pip install pyinstaller
pyinstaller --onefile --windowed --distpath . --workpath build --specpath build --name app --add-data "$PWD/agents/image_prompts/image_agents_default.md:agents/image_prompts" app.py
```

`--distpath .`로 exe를 저장소 루트에 바로 생성한다 — `config.py`의 `_WORK_ROOT`가
(얼어붙은 실행 파일일 때는) exe 자신의 위치를 기준으로 `NaverBlogCrawlingByPlayWright/`,
`source/NaverAutoWrite/`, `PostResult/`를 찾으므로, exe가 `dist/` 등 다른 위치에 있으면 이 폴더들을
찾지 못한다. 빌드된 `app.exe`는 저장소 루트(이 폴더들과 같은 위치)에 그대로 둬야 한다.
별도 디렉터리에 배포할 때는 작성 지침이 든 `agents/` 폴더를 exe 옆에 둔다.
기본 이미지 프롬프트 파일이 없으면 실행 파일에 포함된 기본값으로 만들어지며, 기존 파일은 그대로 사용한다.

`NaverBlogCrawlingByPlayWright/`, `source/NaverAutoWrite/`는 각각 별도의 완성 프로그램이므로
오케스트레이터 exe에 번들되지 않는다 — exe 옆에 그대로 있어야 하고, 각 폴더의 `.env`와
파이썬 실행 환경(현재는 오케스트레이터 venv에 두 서브 프로젝트 의존성을 모두 설치해
`python`으로 실행)이 그대로 필요하다.

## 관련 문서

- `docs/PRD.md` — 제품 요구사항 명세
- `docs/ROADMAP.md` — Phase/Task 단위 구현 계획 및 진행 현황
- `docs/MANUAL_QA_CHECKLIST.md` — 데스크톱 GUI 수동 QA 체크리스트

## 모델 및 이미지 도구 (2026-10-27 갱신)

- Codex는 GPT-6.2 Sol(기본), GPT-6.2 Astra, GPT-6.1 Sol, GPT-6.1 Terra, GPT-6 Astra, GPT-6 Sol, GPT-6 Luna를 지원한다. 모든 Codex 호출의 추론 강도는 `low`다.
- Codex의 사용자 이미지 프롬프트는 `imagegen`에 GPT Image 2.5 Flare를 요청한다. Luna는 Low 품질을 요청한다. 적용 가능한 이미지 모델과 품질은 내장 도구에 따라 다르다.
- Claude의 `sonnet`/`haiku`는 로컬에서 설정된 최신 별칭을 사용한다. 기본 이미지 경로에서 WebSearch와 WebFetch로 실제 사진 후보를 찾는다.
- 이전 GPT-5.5/5.6 및 Tera/Runa 저장값은 최신 선택값으로 해석한다. 사용자 저장 파일은 일괄 덮어쓰지 않는다. 실행 중인 앱은 다시 열어야 목록이 갱신된다.
- 근거: https://learn.chatgpt.com/docs/models · https://developers.openai.com/api/docs/guides/image-generation · https://platform.claude.com/docs/en/models/overview · https://code.claude.com/docs/en/model-config

### 스타일 작업 설정 안내
‘스타일 분석 멀티작업’ 탭의 ‘새 스타일 분석 작업’에서 생성한다. 크롤링은 항상 사용(기본 3건), 이미지 수는 첫 글 기준 최대 15장, AGENTS.md는 작업별 자동 생성하므로 수동 선택 항목이 없다. 일반 작업 창은 ‘새 일반 태스크’로 구분하며 기존 수동 설정을 유지한다. 작업 상세에도 자동 설정으로 표시한다.


### 네이버 로그인 세션 (2026-11-01)

계정 관리에서 표시 이름, 네이버 ID, 블로그 ID와 선택적 카테고리를 다시 등록한 뒤 로그인 버튼을 눌러 열린 브라우저에서 직접 로그인한다. 식별 정보만 `account_profiles.json`에 저장하며 비밀번호는 저장하지 않는다. 기존 계정 목록은 자동 이전하지 않는다. 로그인 상태는 계정별 브라우저 프로필에 저장되어 다음 실행에서도 재사용된다. 세션이 만료되면 다시 직접 로그인한다.

GUI 발행의 신규 계정별 크롬 프로필은 `data/login_sessions/<계정 ID의 SHA-256>/`에 저장하며 Git에서 제외한다. 기존 `source/NaverAutoWrite/.naver_session/<account_id>/`가 있으면 데이터를 복사하거나 삭제하지 않고 기존 위치에서 사용한다. 양쪽 경로가 모두 있으면 충돌로 중단한다. 기존 공용 프로필은 계정에 자동 배정하지 않는다. `--session-file` CLI 인자는 계속 사용할 수 있다. 같은 프로필을 다른 브라우저에서 사용 중이면 닫은 후 재시도해야 한다. 고정 9333 포트에 연결하거나 점유 프로세스를 종료하지 않는다.

유효 세션 확인은 계정정보 페이지의 인증 쿠키와 표시된 계정 ID를 함께 확인하며, 확인할 수 없으면 발행을 중단한다. 실제 네이버 계정정보 페이지의 표시 방식과 로그인·재시작·발행 흐름은 실계정으로 아직 검증하지 않았으므로, 환경에 따라 정상 로그인도 확인 실패할 수 있다. 수동 로그인은 자동 자격증명 입력으로 전환하지 않는다. 세션 폴더에는 로그인 정보가 들어 있으므로 공유하거나 저장소에 추가하지 않는다.

새 로그인이 필요하면 표시된 브라우저에서 사용자가 직접 로그인한다. 이전 작업의 `auto` 설정도 수동 로그인으로 처리하며, 신규 로그인이 필요한 헤드리스 실행은 오류로 중단한다. 쇼핑 글쓰기의 글쓰기 전 이미지 검색은 해당 검색·첨부 버튼으로 이미지를 먼저 가져온다.
