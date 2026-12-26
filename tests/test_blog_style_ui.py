import json
import sys
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from source.core import blog_style, shopping_session
from source.ui import app
from source.style_multitask import crawl_worker, runner, storage


def test_style_crawler_preserves_hub_search_rank(monkeypatch, tmp_path):
    first_url = "https://blog.naver.com/first/1"
    second_url = "https://blog.naver.com/second/2"
    search = Mock(return_value=[
        {"link": "https://example.com/other"},
        {"link": first_url},
        {"link": second_url},
    ])
    crawler = Mock()
    crawler.session.get.return_value.content = b"<p>Sample body</p>"
    crawler.extract_title.return_value = "First"
    crawler.crawl_blog_post.return_value = ("Second", "Second body", None, None, None)
    monkeypatch.setitem(sys.modules, "blogcontentsClawring", SimpleNamespace(
        search_blog_items=search,
        NaverBlogCrawler=lambda: crawler,
        _browser_headers=lambda **kwargs: {},
    ))
    profile = SimpleNamespace(body_text="First body", public_metrics=lambda: {"body_chars": 10})
    monkeypatch.setitem(
        sys.modules, "style_multitask.profile",
        SimpleNamespace(analyze_first_html=lambda html: profile),
    )
    monkeypatch.setattr(sys, "path", sys.path.copy())

    crawl_worker.run(tmp_path, "example", 3, tmp_path)

    search.assert_called_once_with("example", 3)
    manifest = json.loads((tmp_path / "source_manifest.json").read_text(encoding="utf-8"))
    assert [
        (item["filtered_rank"], item["search_rank_raw"], item["url"])
        for item in manifest["sources"]
    ] == [(1, 2, first_url), (2, 3, second_url)]


def test_style_launcher_passes_hub_settings_to_crawler(monkeypatch, tmp_path):
    environment = {"NAVER_API_HUB_CLIENT_ID": "fake", "NAVER_API_HUB_CLIENT_SECRET": "fake-secret"}
    monkeypatch.setattr(runner, "RUNS_ROOT", tmp_path)
    monkeypatch.setattr(runner, "crawler_environment", lambda: environment)
    monkeypatch.setattr(runner.config, "parse_ai_model", lambda model: ("codex", model))
    run = Mock(return_value=runner.subprocess_runner.CANCELED_RC)
    monkeypatch.setattr(runner.subprocess_runner, "run", run)
    context = runner.pipeline.PipelineContext(keyword="example", crawl_count=3)

    result = runner.run_style_pipeline(context)

    run.assert_called_once()
    assert run.call_args.kwargs["env"] == environment
    assert result["steps"]["crawl"]["status"] == "canceled"


@pytest.fixture
def window(qtbot, monkeypatch, tmp_path):
    for name in (
        "QUEUE_STATE_JSON_PATH",
        "TASKS_JSON_PATH",
        "INPUT_DEFAULTS_JSON_PATH",
        "ACCOUNT_PROFILES_JSON_PATH",
        "LAST_ACCOUNT_JSON_PATH",
        "POST_RESULT_ROOT",
        "AGENTS_DIR",
    ):
        monkeypatch.setattr(app.config, name, tmp_path / name)
    app.config.AGENTS_DIR.mkdir()
    agents_path = app.config.AGENTS_DIR / "AGENTS.md"
    agents_path.write_text("# 기본 지침", encoding="utf-8")
    monkeypatch.setattr(app.config, "AGENTS_MD_PATH", agents_path)
    monkeypatch.setattr(storage, "STYLE_TASKS_PATH", tmp_path / "style_tasks.json")
    monkeypatch.setattr(shopping_session, "load_settings", shopping_session.ShoppingSettings)
    result = app.MainWindow()
    qtbot.addWidget(result)
    return result


@pytest.mark.parametrize(
    ("generation_first", "cancel_analysis"),
    [(True, False), (False, False), (True, True)],
)
def test_blog_style_and_generation_coexist(window, qtbot, monkeypatch, generation_first, cancel_analysis):
    old_agents = app.config.AGENTS_DIR / "AGENTS_기존.md"
    old_agents.write_text("# 기존 지침", encoding="utf-8")
    new_agents = app.config.AGENTS_DIR / "AGENTS_새블로그.md"
    editor = window.agents_editor_tab
    editor.refresh_agents_files()
    window._refresh_writing_agents_choices()
    choices = [window.input_tab.agents_md_combo, editor.agents_file_combo, window.shopping_pages.agents_combo]
    for combo in choices:
        combo.setCurrentIndex(combo.findData(str(old_agents)))
    editor.text_edit.insertPlainText("저장하지 않은 편집")
    dirty_text = editor.text_edit.toPlainText()
    model = window.input_tab.ai_model_combo
    model.setCurrentIndex(model.count() - 1)
    selected_model = model.currentData()

    generation_started = Event()
    release_generation = Event()
    analysis_started = Event()
    release_analysis = Event()

    def generate(context, *, on_step, cancel_event):
        generation_started.set()
        assert release_generation.wait(timeout=10)
        return {"steps": {"generate": {"status": "success"}}}

    def analyze(url, *, on_progress, cancel_event):
        assert url == "https://blog.example/"
        on_progress("공개 글을 읽는 중입니다.")
        analysis_started.set()
        assert release_analysis.wait(timeout=10)
        if cancel_event.is_set():
            raise blog_style.BlogStyleCancelled()
        new_agents.write_text("# 새 작성 지침", encoding="utf-8")
        return new_agents

    monkeypatch.setattr(app.pipeline, "run_pipeline", generate)
    monkeypatch.setattr(blog_style, "analyze_blog_style", analyze)
    page = window.blog_style_page
    item = window.navigation.findItems("블로그 스타일 분석", app.Qt.MatchFlag.MatchExactly)[0]
    assert item.parent() is None
    window.navigation.setCurrentItem(item)
    assert window.pages.currentWidget() is page
    page.url_edit.setText("  https://blog.example/  ")
    queue = window.job_queue
    context = app.PipelineContext(keyword="기존 글 생성", review_draft=False, ai_model=selected_model)

    try:
        if generation_first:
            job = queue.enqueue(context, "기존 글 생성")
            qtbot.waitUntil(generation_started.is_set)
            page.start_button.click()
        else:
            page.start_button.click()
            qtbot.waitUntil(analysis_started.is_set)
            assert queue.current_job() is None
            assert queue.pending_jobs() == []
            assert not app.config.QUEUE_STATE_JSON_PATH.exists()
            job = queue.enqueue(context, "기존 글 생성")
        qtbot.waitUntil(generation_started.is_set)
        qtbot.waitUntil(analysis_started.is_set)
        qtbot.waitUntil(lambda: page.status_label.text() == "공개 글을 읽는 중입니다.")
        assert "공개 글을 읽는 중입니다." in page.progress_log.toPlainText()
        assert not page.start_button.isEnabled()
        assert page.cancel_button.isEnabled()
        assert len(queue.active_workers()) == 1
        generation_worker = queue.active_workers()[0]
        assert page.active_worker() is not generation_worker
        queue_before = app.config.QUEUE_STATE_JSON_PATH.read_bytes()

        if cancel_analysis:
            page.cancel_button.click()
        release_analysis.set()
        qtbot.waitUntil(page.start_button.isEnabled)
        assert not page.cancel_button.isEnabled()
        assert queue.current_job() is job
        assert queue.active_workers() == [generation_worker]
        assert not generation_worker.cancel_event.is_set()
        assert app.config.QUEUE_STATE_JSON_PATH.read_bytes() == queue_before
        assert model.currentData() == generation_worker.context.ai_model == selected_model

        for combo in choices:
            assert combo.currentData() == str(old_agents)
        assert editor.text_edit.toPlainText() == dirty_text
        if cancel_analysis:
            assert page.status_label.text() == "분석을 취소했습니다."
            assert not page.result_label.text()
            assert not new_agents.exists()
        else:
            assert page.result_label.text() == str(new_agents)
            assert "샘플 리뷰를 반영한 작성 지침을 만들었습니다." in page.progress_log.toPlainText()
            for combo in choices:
                assert combo.findData(str(new_agents)) >= 0
            for dialog in (app.TaskEditDialog(), app.BulkQueueEditDialog(context, count=2)):
                qtbot.addWidget(dialog)
                assert dialog.agents_md_combo.findData(str(new_agents)) >= 0
    finally:
        release_analysis.set()
        release_generation.set()
        qtbot.waitUntil(page.start_button.isEnabled)
        qtbot.waitUntil(lambda: queue.current_job() is None)


def test_failed_or_cancelled_analysis_can_be_retried(window, qtbot, monkeypatch):
    started = Event()
    page = window.blog_style_page
    error = "공개 게시글을 읽을 수 없습니다."

    def fail(url, *, on_progress, cancel_event):
        raise ValueError(error)

    def cancel(url, *, on_progress, cancel_event):
        started.set()
        assert cancel_event.wait(timeout=10)
        raise blog_style.BlogStyleCancelled()

    monkeypatch.setattr(blog_style, "analyze_blog_style", fail)
    page.url_edit.setText("https://blog.example/")
    page.url_edit.returnPressed.emit()
    qtbot.waitUntil(page.start_button.isEnabled)
    assert error in page.status_label.text()
    assert not page.result_label.text()

    monkeypatch.setattr(blog_style, "analyze_blog_style", cancel)
    page.start_button.click()
    try:
        qtbot.waitUntil(started.is_set)
        page.cancel_button.click()
        qtbot.waitUntil(page.start_button.isEnabled)
        assert page.status_label.text() == "분석을 취소했습니다."
        assert not page.result_label.text()
        assert list(app.config.AGENTS_DIR.iterdir()) == [app.config.AGENTS_MD_PATH]
    finally:
        page.cancel_analysis()
        qtbot.waitUntil(page.start_button.isEnabled)


def test_closing_during_analysis_cancels_without_persisting_queue(window, qtbot, monkeypatch):
    started = Event()
    cancelled = Event()
    release = Event()
    stopped = Event()
    page = window.blog_style_page

    def analyze(url, *, on_progress, cancel_event):
        started.set()
        assert cancel_event.wait(timeout=10)
        cancelled.set()
        assert release.wait(timeout=10)
        stopped.set()
        raise blog_style.BlogStyleCancelled()

    question = Mock(side_effect=[app.QMessageBox.StandardButton.No, app.QMessageBox.StandardButton.Yes])
    monkeypatch.setattr(app.QMessageBox, "question", question)
    monkeypatch.setattr(blog_style, "analyze_blog_style", analyze)
    window.show()
    page.url_edit.setText("https://blog.example/")
    page.start_button.click()
    try:
        qtbot.waitUntil(started.is_set)
        assert not window.close()
        assert page.active_worker().isRunning()
        assert not window.close()
        qtbot.waitUntil(cancelled.is_set)
        timer_fired = Event()
        app.QTimer.singleShot(0, timer_fired.set)
        qtbot.waitUntil(timer_fired.is_set)
        assert window.isVisible()
        assert not stopped.is_set()
        assert not window.close()
        assert question.call_count == 2

        release.set()
        qtbot.waitUntil(lambda: not window.isVisible())
        assert stopped.is_set()
        assert page.active_worker() is None
        assert "블로그 스타일 분석" in question.call_args.args[2]
        assert "대기열" not in question.call_args.args[2]
        assert not app.config.QUEUE_STATE_JSON_PATH.exists()
    finally:
        release.set()
        page.cancel_analysis()
        qtbot.waitUntil(page.start_button.isEnabled)
