import json
import logging
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
import pytest
from source.core import subprocess_runner, pipeline


def test_log_indexes_are_unique_and_legacy_names_remain(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline.config, "PUBLISH_LOG_DIR", tmp_path)
    legacy = tmp_path / "001_2026-11-22_09-25-02-557837_이전 글_Chrome 연결 실패.txt"
    legacy.write_text("previous", encoding="utf-8")

    def save(number):
        pipeline._save_diagnostic_log(f"제목_{number}?:", "Chrome 연결", f"attempt-{number}", [str(number)])

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(save, range(8)))
    save(8)

    paths = sorted(tmp_path.glob("???_[[]fail]_*_Chrome 연결 실패.txt"))
    assert [path.name.split("_")[0] for path in paths] == [f"{num:03d}" for num in range(2, 11)]
    assert {path.read_text(encoding="utf-8").strip() for path in paths} == set(map(str, range(9)))
    assert legacy.read_text(encoding="utf-8") == "previous"


@pytest.mark.parametrize(
    ("exit_code", "status", "tag", "outcome"),
    [(0, "success", "[pass]", "성공"), (subprocess_runner.CANCELED_RC, "canceled", "[fail]", "취소")],
)
def test_publish_saves_result_log_without_warnings(tmp_path, monkeypatch, exit_code, status, tag, outcome):
    log_dir = tmp_path / "log"
    monkeypatch.setattr(pipeline.config, "PUBLISH_LOG_DIR", log_dir)
    monkeypatch.setattr(pipeline.image_optimizer, "prepare_publish_images", lambda *args: (args[0], None))
    monkeypatch.setattr(pipeline.subprocess_runner, "run", lambda *args, **kwargs: exit_code)

    assert pipeline.run_publish(tmp_path / "글.md", tmp_path) == (status, None)
    (path,) = log_dir.glob("*.txt")
    assert path.name.startswith(f"001_{tag}_")
    assert path.name.endswith(f" {outcome}.txt")


def test_ai_text_not_logged_but_result_preserved(tmp_path,caplog):
    output=tmp_path/'response.txt';lines=[]
    with caplog.at_level(logging.INFO):
        rc=subprocess_runner.run([sys.executable,'-c',"import sys; sys.stdin.read(); print('PRIVATE_ARTICLE_CONTENT')"],
            input_text='PRIVATE_CRAWLED_SOURCE',tee_path=output,on_output=lines.append)
    assert rc==0 and output.read_text().strip()=='PRIVATE_ARTICLE_CONTENT'
    assert 'PRIVATE_ARTICLE_CONTENT' not in caplog.text
    assert 'PRIVATE_CRAWLED_SOURCE' not in caplog.text
    assert not lines
    assert 'rc=0' in caplog.text

def test_crawl_quiet_output(caplog):
    with caplog.at_level(logging.INFO):
        rc=subprocess_runner.run([sys.executable,'-c',"print('PRIVATE_CRAWL_BODY')"],log_output=False)
    assert rc==0 and 'PRIVATE_CRAWL_BODY' not in caplog.text

def test_auth_error_output_still_logged(caplog):
    lines=[]
    with caplog.at_level(logging.INFO):
        rc=subprocess_runner.run([sys.executable,'-c',"print('AUTH_DIAGNOSTIC'); raise SystemExit(3)"],on_output=lines.append)
    assert rc==3 and 'AUTH_DIAGNOSTIC' in caplog.text and lines==['AUTH_DIAGNOSTIC']

def test_save_returns_specific_error(tmp_path,monkeypatch,caplog):
    log_dir = tmp_path / "log"
    monkeypatch.setattr(pipeline.config, "PUBLISH_LOG_DIR", log_dir)
    monkeypatch.setattr(pipeline.image_optimizer,'prepare_publish_images',lambda *a:(a[0],None))
    def run(*args, **kwargs):
        script = (
            "print('진단: 글 제목=실제 글 제목'); "
            "print('진단: 본문 입력 전 인증 확인 시작'); "
            "print('진단: 에디터 요소=0'); "
            "print('진단: 본문 입력 전 인증 확인 실패 (0.01초, SessionVerificationError)'); "
            "print('에러: 인증 확인 불가: 에디터를 찾지 못했습니다.'); "
            "raise SystemExit(3)"
        )
        return original_run([sys.executable, "-c", script], on_output=kwargs["on_output"])
    original_run = pipeline.subprocess_runner.run
    monkeypatch.setattr(pipeline.subprocess_runner,'run',run)
    with caplog.at_level(logging.INFO):
        status,error=pipeline.run_publish(tmp_path/'테스트 글.md',tmp_path)
    assert status=='failed' and error=='인증 확인 불가: 에디터를 찾지 못했습니다.'
    assert "진단: 에디터 요소=0" in caplog.text
    assert "실패 로그 저장" in caplog.text
    (log_path,) = log_dir.glob("001_[[]fail]_20*_*_실제 글 제목_본문 입력 전 인증 확인 SessionVerificationError 실패.txt")
    saved = log_path.read_text(encoding="utf-8")
    assert "진단: 에디터 요소=0" in saved
    assert error in saved
    assert "CLI 종료 코드 3" in saved


def test_body_timeout_step_is_in_failure_filename(tmp_path, monkeypatch):
    log_dir = tmp_path / "log"
    monkeypatch.setattr(pipeline.config, "PUBLISH_LOG_DIR", log_dir)
    monkeypatch.setattr(pipeline.image_optimizer, "prepare_publish_images", lambda *args: (args[0], None))
    error = "본문 입력 시간 초과 (블록 2 소제목 입력)"

    def run(*args, on_output, **kwargs):
        on_output("진단: 본문 입력 시작")
        on_output("진단: 본문 세부 단계 실패 - 단계=블록 2 소제목 입력, 경과=30.00초, 예외=TimeoutError")
        on_output("진단: 본문 입력 실패 (36.77초, EditorError)")
        on_output(f"에러: {error}")
        return 1

    monkeypatch.setattr(pipeline.subprocess_runner, "run", run)
    assert pipeline.run_publish(tmp_path / "글.md", tmp_path) == ("failed", error)
    (path,) = log_dir.glob("001_*_글_본문 입력 블록 2 소제목 입력 TimeoutError 실패.txt")
    assert "CLI 종료 코드 1" in path.read_text(encoding="utf-8")


def test_publish_process_termination_records_last_body_action(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline.config, "PUBLISH_LOG_DIR", tmp_path / "log")
    monkeypatch.setattr(pipeline.image_optimizer, "prepare_publish_images", lambda *args: (args[0], None))

    def run(*args, on_output, **kwargs):
        on_output("진단: 본문 입력 시작")
        on_output("진단: 본문 세부 단계 시작 - 단계=블록 1 문단 입력")
        on_output("진단: 본문 세부 단계 시작 - 단계=블록 2 이미지 업로드")
        return 0x40010004

    monkeypatch.setattr(pipeline.subprocess_runner, "run", run)
    status, error = pipeline.run_publish(tmp_path / "글.md", tmp_path)
    assert status == "failed"
    assert "네이버 임시저장 내역을 확인" in error
    (path,) = (tmp_path / "log").glob("*_본문 입력 CLI 비정상 종료 실패.txt")
    saved = path.read_text(encoding="utf-8")
    assert "0x40010004, DBG_TERMINATE_PROCESS" in saved
    assert "종료 전 마지막 본문 동작 — 블록 2 이미지 업로드" in saved


@pytest.mark.parametrize("exit_code", [3221226091, -1073741205])
def test_generation_session_shutdown_is_reported(tmp_path, monkeypatch, exit_code):
    monkeypatch.setattr(pipeline.config, "PUBLISH_LOG_DIR", tmp_path / "log")
    monkeypatch.setattr(pipeline.config, "parse_ai_model", lambda _: ("codex", "test-model"))
    monkeypatch.setattr(pipeline, "_build_generation_prompt", lambda *args, **kwargs: "PRIVATE_PROMPT")
    monkeypatch.setattr(pipeline.subprocess_runner, "run", lambda *args, **kwargs: exit_code)
    errors = []
    status, _, _ = pipeline.run_generation(pipeline.PipelineContext(keyword="글"), tmp_path, [], on_error=errors.append)
    assert status == "failed"
    assert errors == [pipeline.GENERATION_SESSION_SHUTDOWN_ERROR]
    (path,) = (tmp_path / "log").glob("*_Windows 세션 종료 중 AI CLI 초기화 실패.txt")
    saved = path.read_text(encoding="utf-8")
    assert "0xC000026B (STATUS_DLL_INIT_FAILED_LOGOFF)" in saved
    assert "PRIVATE_PROMPT" not in saved


@pytest.mark.parametrize(("exit_code", "error"), [
    (1073807364, pipeline.GENERATION_CLI_TERMINATED_ERROR),
    (-1073741205, pipeline.GENERATION_SESSION_SHUTDOWN_ERROR),
])
@pytest.mark.parametrize("writes_draft", [False, True])
def test_windows_interruption_preserves_markdown_and_ignores_old_response(tmp_path, monkeypatch, exit_code, error, writes_draft):
    monkeypatch.setattr(pipeline.config, "PUBLISH_LOG_DIR", tmp_path / "log")
    work = tmp_path / "work"
    output = work / "output"
    output.mkdir(parents=True)
    expected = work / "글.md"
    recovered = output / "새 초안.md"
    old_article = work / "기존 글.md"
    old_article.write_bytes(b"# Previous draft\r\n\r\nPreviously saved text.\r\n")
    fallback = output / "last_message.txt"
    fallback.write_text("# Old response", encoding="utf-8")
    draft_bytes = b"# New draft\r\n\r\nText before interruption.\r\n![image](missing.jpg)\r\n"

    def run(*args, on_diagnostic_line, **kwargs):
        on_diagnostic_line('{"type": "turn.failed", "error": {"message": "connection reset"}}', False)
        if writes_draft:
            recovered.write_bytes(draft_bytes)
        return exit_code

    def unexpected_review(*args):
        pytest.fail("Interrupted generation must stop before review or publication")

    monkeypatch.setattr(pipeline.subprocess_runner, "run", run)
    monkeypatch.setattr(pipeline, "_review_draft", unexpected_review)
    errors = []
    context = pipeline.PipelineContext(keyword="글", ai_model="codex:test-model")
    status, draft, images = pipeline.run_generation(context, work, [], on_error=errors.append)
    assert (status, draft, images) == ("failed", recovered if writes_draft else expected, [])
    assert errors == [error]
    assert not expected.exists()
    assert old_article.read_bytes() == b"# Previous draft\r\n\r\nPreviously saved text.\r\n"
    assert fallback.read_text(encoding="utf-8") == "# Old response"
    if writes_draft:
        assert recovered.read_bytes() == draft_bytes
        assert pipeline.draft_review_blocked(recovered, work)
        assert not (work / recovered.name).exists()


def test_windows_session_shutdown_during_independent_review_blocks_publication(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline.config, "PUBLISH_LOG_DIR", tmp_path / "log")
    work = tmp_path / "work"
    work.mkdir()
    draft = work / "글.md"
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        if "--output-schema" in args:
            return -1073741205
        draft.write_text("# 글\n\n검토에 전달할 본문입니다.\n", encoding="utf-8")
        return 0

    monkeypatch.setattr(pipeline.subprocess_runner, "run", run)
    monkeypatch.setattr(pipeline, "run_publish", lambda *args, **kwargs: pytest.fail("Unexpected publication"))
    context = pipeline.PipelineContext(keyword="글", ai_model="codex:test-model", reuse_work_dir=work)
    result = pipeline.run_pipeline(context)
    assert result["steps"]["generate"] == {"status": "failed", "error": pipeline.GENERATION_SESSION_SHUTDOWN_ERROR}
    assert result["steps"]["publish"] == {"status": "skipped"}
    assert len(calls) == 2
    assert pipeline.draft_review_blocked(draft, work)
    assert draft.is_file()


@pytest.mark.parametrize("failed", [True, False])
def test_publish_persists_table_failure_or_saved_with_warnings(tmp_path, monkeypatch, caplog, failed):
    monkeypatch.setattr(pipeline.config, "PUBLISH_LOG_DIR", tmp_path / "log")
    monkeypatch.setattr(pipeline.image_optimizer, "prepare_publish_images", lambda *args: (args[0], None))
    warning = "진단: 링크 미적용 또는 결과 불명 - 번호=2, 도메인=example.test, 단계=미리보기 응답 대기"
    table_failure = "진단: 표 2 실패 - 단계=최종 셀 검증, 목표=2행 3열, 원인=행=2, 열=1, 예상=12자, 관측=0자"

    def run(*args, on_output, **kwargs):
        on_output(warning)
        if failed:
            on_output(table_failure)
            on_output("진단: 본문 입력 실패 (2.00초, EditorError)")
            on_output("에러: 표 작성 실패")
            return 1
        on_output("진단: 표 경고 - 열 너비 목표 미달")
        on_output("진단: 임시저장 완료 후 앱이 작성 탭을 닫았습니다.")
        return 0

    monkeypatch.setattr(pipeline.subprocess_runner, "run", run)
    with caplog.at_level(logging.INFO):
        status, error = pipeline.run_publish(tmp_path / "글.md", tmp_path)
    (log_path,) = (tmp_path / "log").glob("*.txt")
    saved = log_path.read_text(encoding="utf-8")
    assert warning in saved
    if failed:
        assert (status, error) == ("failed", "표 작성 실패")
        assert log_path.name.startswith("001_[fail]_")
        assert log_path.name.endswith("_표 2 최종 셀 검증 실패.txt")
        assert table_failure in saved
    else:
        assert (status, error) == ("success", None)
        assert log_path.name.startswith("001_[pass]_")
        assert log_path.name.endswith("_링크 카드 미적용 또는 결과 불명 1건, 표 열 너비 경고 1건 경고.txt")
        assert "링크 카드 미적용 또는 결과 불명 1건" in caplog.text
        assert "표 열 너비 경고 1건" in saved
        assert "앱이 작성 탭을 닫았습니다" in saved


@pytest.mark.parametrize(
    ("script_end", "stage", "reason"),
    [
        ("raise SystemExit(9)", "AI 글쓰기 CLI 실행", "종료 코드 9"),
        ("pass", "AI 글쓰기 결과 확인", "Markdown 초안"),
        ("import time; time.sleep(5)", "Codex 응답 대기 시간 초과", "초과"),
        (
            "print('ERROR connection refused (os error 10013) PRIVATE_STDERR', file=sys.stderr); raise SystemExit(1)",
            "Codex 연결 오류",
            "CLI 종료 코드 1",
        ),
        (
            "print('{\"type\":\"error\",\"message\":\"Reconnecting... 2/5 PRIVATE_RETRY\"}'); "
            "print('{\"type\":\"turn.failed\",\"error\":{\"message\":\"connection reset PRIVATE_ERROR\"}}')",
            "Codex 연결 오류",
            "CLI 종료 코드 0",
        ),
    ],
)
def test_ai_generation_failure_log(tmp_path, monkeypatch, caplog, script_end, stage, reason):
    log_dir = tmp_path / "log"
    monkeypatch.setattr(pipeline.config, "PUBLISH_LOG_DIR", log_dir)
    monkeypatch.setattr(pipeline.config, "AI_GENERATION_TIMEOUT_SEC", 1 if "sleep" in script_end else 10)
    monkeypatch.setattr(pipeline.config, "parse_ai_model", lambda _: ("codex", "test-model"))
    monkeypatch.setattr(pipeline, "_build_generation_prompt", lambda *args, **kwargs: "PRIVATE_PROMPT")
    monkeypatch.setattr(pipeline, "_sync_agents_md_for_codex_discovery", lambda *args: None)
    script = (
        "import sys; assert '--json' in sys.argv; sys.stdin.read(); "
        "print('{\"type\":\"turn.started\"}'); "
        "print('{\"type\":\"item.completed\",\"item\":{\"type\":\"agent_message\",\"text\":\"PRIVATE_RESPONSE\"}}'); "
        "print('{\"type\":\"item.completed\",\"item\":{\"type\":\"command_execution\","
        "\"exit_code\":4,\"command\":\"PRIVATE_COMMAND\",\"aggregated_output\":\"PRIVATE_TOOL_OUTPUT\"}}'); "
        + script_end
    )
    monkeypatch.setattr(pipeline.config, "build_codex_exec_args", lambda *a, **k: [sys.executable, "-c", script])
    with caplog.at_level(logging.INFO):
        status, _, _ = pipeline.run_generation(pipeline.PipelineContext(keyword="테스트 글"), tmp_path, [])
    assert status == "failed"
    (path,) = log_dir.glob(f"001_*_테스트 글_{stage} 실패.txt")
    saved = path.read_text(encoding="utf-8")
    for log in (saved, caplog.text):
        assert "글쓰기 요청 전송 완료" in log
        assert reason in log
        if "sleep" not in script_end:
            assert "Codex 처리 시작" in log
            assert "Codex 명령 실행 종료 코드 4" in log
        if "Reconnecting" in script_end:
            assert "Codex 재연결 시도 2/5" in log
        if "10013" in script_end:
            assert "Windows 소켓 오류 10013" in log
        if "sleep" in script_end:
            assert "앱 제한 시간 1초 경과로 프로세스 종료" in log
        assert "PRIVATE_" not in log


@pytest.mark.parametrize("canceled", [False, True])
def test_codex_interrupted_turn_log(tmp_path, monkeypatch, canceled):
    work = tmp_path / "work"
    work.mkdir()
    log_dir = tmp_path / "log"
    monkeypatch.setattr(pipeline.config, "PUBLISH_LOG_DIR", log_dir)
    monkeypatch.setattr(pipeline, "_sync_agents_md_for_codex_discovery", lambda *args: None)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    session_id = "01a2559d-c2a9-7431-b70a-8f3998dd71a7"
    day = tmp_path / "sessions" / date.today().strftime("%Y/%m/%d")
    day.mkdir(parents=True)
    rollout = day / f"rollout-test-{session_id}.jsonl"
    rollout.write_text("\n".join(json.dumps({"payload": payload}) for payload in (
        {"type": "task_started"},
        {"type": "custom_tool_call_output", "output": "aborted by user after 1.8s"},
        {"type": "turn_aborted", "reason": "interrupted", "other": "PRIVATE_TRANSCRIPT"},
    )), encoding="utf-8")

    def run(*args, on_diagnostic_line, **kwargs):
        for event in (
            {"type": "thread.started", "thread_id": session_id},
            {"type": "turn.started"},
            {"type": "item.completed", "item": {"id": "command", "type": "command_execution",
             "exit_code": 1, "aggregated_output": "Cannot find path PRIVATE_PATH/memory-bank/handoff.md"}},
            {"type": "item.started", "item": {"id": "first-search", "type": "web_search"}},
            {"type": "item.completed", "item": {"id": "first-search", "type": "web_search"}},
            {"type": "item.started", "item": {"id": "second-search", "type": "web_search"}},
        ):
            on_diagnostic_line(json.dumps(event), False)
        (work / "output" / "last_message.txt").touch()
        return subprocess_runner.CANCELED_RC if canceled else 1

    monkeypatch.setattr(pipeline.subprocess_runner, "run", run)
    context = pipeline.PipelineContext(keyword="검색 중단", ai_model="codex:test-model")
    status, draft, _ = pipeline.run_generation(context, work, [])
    (log,) = log_dir.glob("*.txt")
    saved = log.read_text(encoding="utf-8")
    assert status == ("canceled" if canceled else "failed")
    assert f"세션 ID={session_id}" in saved
    assert "파일 경로 없음 (memory-bank/handoff.md)" in saved
    assert "턴=완료 이벤트 없음 · 진행 중 도구=웹 검색" in saved
    assert "도구 중단 메시지(aborted by user)" in saved
    assert "턴 중단(interrupted) · 신호 발신자 미기록" in saved
    assert "PRIVATE_" not in saved
    if canceled:
        assert "앱 취소 요청으로 프로세스 종료" in saved
        assert not draft.exists()
    else:
        assert "앱 취소 및 시간 초과 미감지" in saved
        assert "Markdown 직접 생성 없음 · CLI 마지막 응답=0자" in saved
        assert draft.stat().st_size == 0


@pytest.mark.parametrize("failure", ["usage_limit", "missing_images", "reference_download"])
def test_pipeline_reports_shared_cli_failure_separately_from_missing_images(tmp_path, monkeypatch, failure):
    work_dir = tmp_path / "post"
    monkeypatch.setattr(pipeline.config, "PUBLISH_LOG_DIR", tmp_path / "log")
    monkeypatch.setattr(pipeline.config, "parse_ai_model", lambda _: ("codex", "test-model"))
    monkeypatch.setattr(pipeline.config, "build_codex_exec_args", lambda *args, **kwargs: ["codex", "exec"])
    monkeypatch.setattr(pipeline, "_review_draft", lambda *args: ("success", 0))

    def run(*args, on_diagnostic_line, **kwargs):
        if failure == "usage_limit":
            on_diagnostic_line('{"type":"turn.failed","error":{"message":"usage limit PRIVATE_ERROR"}}', False)
            (work_dir / "output" / "last_message.txt").touch()
            return 1
        on_diagnostic_line('{"type":"turn.completed"}', False)
        (work_dir / "테스트 글.md").write_text("# 테스트 글", encoding="utf-8")
        if failure == "reference_download":
            assert "다른 공개 원문" in kwargs["input_text"]
            manifest_path = re.search(r"output/image-references-[0-9a-f]+\.json", kwargs["input_text"])[0]
            (work_dir / manifest_path).write_text(json.dumps({"images": [
                {"source_page_url": "https://public.example/post", "image_url": "https://public.example/photo.jpg"},
            ]}), encoding="utf-8")
        return 0

    def read(_self, url, *, image=False, referer=None):
        if image:
            raise ValueError("fetch failed: PRIVATE_URL")
        return type("Page", (), {"url": url, "data": b'<img src="/photo.jpg">'})()

    monkeypatch.setattr(pipeline._PublicReader, "read", read)
    monkeypatch.setattr(pipeline.subprocess_runner, "run", run)
    context = pipeline.PipelineContext(
        keyword="테스트 글", reuse_work_dir=work_dir, generate_images=True, review_draft=True,
    )
    monkeypatch.setattr(pipeline, "run_image_generation", lambda *args, **kwargs: ("failed", []))
    result = pipeline.run_pipeline(context, on_review=lambda _: False)
    saved = (work_dir / "result.json").read_text(encoding="utf-8")
    assert json.loads(saved) == result
    assert "PRIVATE_ERROR" not in saved
    steps = result["steps"]
    assert steps["image_gen"]["status"] == "failed"
    image_error = steps["image_gen"]["error"]
    assert (work_dir / "output" / "image_generation_error.txt").read_text(encoding="utf-8") == image_error
    if failure == "usage_limit":
        error = "Codex 사용량 제한 · CLI 종료 코드 1"
        assert steps["generate"] == {"status": "failed", "error": error}
        assert image_error == f"공통 AI CLI 호출 실패로 이미지 결과 없음 ({error})"
        assert steps["publish"] == {"status": "skipped"}
    else:
        assert steps["generate"]["status"] == "failed"
        assert steps["generate"]["error"].startswith("AI 이미지 결과 확인")
        assert steps["publish"] == {"status": "skipped"}
        if failure == "reference_download":
            (log_path,) = (tmp_path / "log").glob("*AI 이미지 결과 확인 실패.txt")
            diagnostic = log_path.read_text(encoding="utf-8")
            assert "이미지 원본 다운로드 실패가 보고됐고" in diagnostic
            assert "output/image_generation_error.txt" in diagnostic
            assert "PRIVATE_URL" not in diagnostic
        else:
            assert image_error.startswith("실제 사진 가공 0/1장.")
            assert "원본 후보 목록을 읽을 수 없습니다" in image_error


def test_draft_card_mismatch_persists_warning_on_success(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline.config, "PUBLISH_LOG_DIR", tmp_path / "log")
    monkeypatch.setattr(pipeline.image_optimizer, "prepare_publish_images", lambda *args: (args[0], None))
    detail = "진단: 링크 카드 대조 - 미확인 출처=3번(example.test, 식별값=1234567890)"

    def run(*args, on_output, **kwargs):
        on_output(detail)
        on_output("진단: 링크 카드 검증 경고 - 예상=6개, 실제=5개, 임시저장을 계속합니다.")
        return 0

    monkeypatch.setattr(pipeline.subprocess_runner, "run", run)
    assert pipeline.run_publish(tmp_path / "글.md", tmp_path) == ("success", None)
    (path,) = (tmp_path / "log").glob("*링크 카드 확인 필요*경고.txt")
    assert detail in path.read_text(encoding="utf-8")
