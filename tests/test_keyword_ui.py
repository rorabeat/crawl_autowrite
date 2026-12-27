import csv
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest

from source.core import blog_style
from source.keyword import ai, analysis, credentials
from source.ui import app, keyword_ui
from tests.test_blog_style_ui import window


@pytest.fixture
def fake_credentials(monkeypatch):
    read = Mock(side_effect=lambda service: ("인증값1", "인증값2") if service == "search"
                else ("1234", "인증값3", "인증값4"))
    monkeypatch.setattr(credentials, "load_credentials", read)
    return read


def result(word, volume, week, month):
    return analysis.KeywordResult(
        keyword=word, key=analysis.normalize(word), seed="국내 온천", pc=volume, mobile=0,
        count_7=week, count_30=month, exact_7=True, exact_30=True,
        title_count_7=week, title_count_30=month, title_exact_7=True, title_exact_30=True,
        blog_sample_limit=100,
        checked_at="2026-12-22T12:00:00+09:00",
    )


def navigate(window, label):
    items = window.navigation.findItems(
        label, app.Qt.MatchFlag.MatchExactly | app.Qt.MatchFlag.MatchRecursive
    )
    window.navigation.setCurrentItem(items[0])


def test_keyword_filters_selection_storage_and_displayed_csv(window, qtbot, monkeypatch, tmp_path, fake_credentials):
    examples = [
        ("가족탕", 8500, 3, 28), ("숙소 추천", 5200, 5, 35), ("노천탕", 4300, 8, 42),
        ("부모님 여행", 3200, 12, 72), ("호텔", 6400, 16, 88), ("당일치기", 2400, 7, 64),
        ("여행 코스", 1800, 9, 61), ("아이와", 1240, 4, 55), ("리조트", 900, 7, 44),
        ("스파", 1200, 18, 95), ('=추천, "목록"', 8700, 41, 220), ("여행", 25000, 325, 1000),
    ]

    def fake_analyze(term, search, ad, cancel, *, on_result, on_progress, maximum_volume, candidates):
        assert term == "국내 온천"
        assert maximum_volume == 0
        assert candidates is None
        assert set(search) == {"client_id", "client_secret"}
        assert set(ad) == {"customer_id", "api_key", "secret_key"}
        on_progress(0, len(examples))
        for index, row in enumerate(examples, 1):
            keyword = result(*row)
            if keyword.keyword == "아이와":
                keyword.title_count_7 = 0
                keyword.title_exact_7 = True
                keyword.title_count_30 = 12
                keyword.title_exact_30 = False
            on_result(keyword)
            on_progress(index, len(examples))

    analyze = Mock(side_effect=fake_analyze)
    monkeypatch.setattr(analysis, "analyze", analyze)
    navigate(window, "저장된 키워드")
    page = window.keyword_page
    assert window.pages.currentWidget() is page
    page.term_edit.setPlainText(" 국내 온천 ")
    page.start_button.click()
    qtbot.waitUntil(lambda: page.active_worker() is None)
    assert window.navigation.currentItem().text(0) == "키워드 발굴"
    assert page.table.rowCount() == 8
    page.only_matching.setChecked(False)
    assert page.table.rowCount() == 12
    page.select_all.click()
    page.only_matching.setChecked(True)
    page.only_matching.setChecked(False)
    assert len(page._selected()) == 8
    page.table.sortItems(2, app.Qt.SortOrder.AscendingOrder)
    assert [row.pc for row in page._visible()] == sorted(row[1] for row in examples)
    assert page.table.item(2, 3).text() == "12"
    path = tmp_path / "키워드.csv"
    monkeypatch.setattr(keyword_ui.QFileDialog, "getSaveFileName", lambda *_: (str(path), "CSV"))
    page.csv_button.click()
    assert path.read_bytes().startswith(b"\xef\xbb\xbf")
    with path.open(encoding="utf-8-sig", newline="") as output:
        rows = list(csv.DictReader(output))
    assert len(rows) == 12
    assert rows[0]["키워드"] == "리조트"
    assert rows[0]["30일 제목 일치"] == "44"
    assert rows[2]["30일 제목 일치"] == "12"
    assert "100" in rows[2]["집계 범위"]
    assert next(row for row in rows if "추천," in row["키워드"])["키워드"] == '\'=추천, "목록"'
    assert all(row["상태"] == "완료" for row in rows)
    page.save_button.click()
    saved = keyword_ui.KeywordPage(page._database, Mock())
    qtbot.addWidget(saved)
    saved.set_saved_mode(True)
    assert saved.table.rowCount() == 8
    assert next(row for row in saved._visible() if row.keyword == "아이와").title_count_30 == 12
    saved.select_all.click()
    saved.save_button.click()
    page.set_saved_mode(True)
    assert page.table.rowCount() == 0
    analyze.assert_called_once()


def test_monthly_volume_ranges_in_table_filter_and_csv(qtbot, tmp_path):
    page = keyword_ui.KeywordPage(tmp_path / 'keywords.db', Mock())
    qtbot.addWidget(page)
    mixed = result('일부 낮음', 120, 2, 6)
    mixed.mobile = '< 10'
    low = result('둘 다 낮음', '< 10', 0, 0)
    low.mobile = '< 10'
    unmatched = result('일치 없음', None, 0, 0)
    unmatched.mobile = None
    unmatched.search_keyword_matched = False
    missing = result('모바일 누락', 120, 0, 0)
    missing.mobile = None
    missing.search_keyword_matched = True
    page._results = {row.key: row for row in (mixed, low, unmatched, missing)}
    page.only_matching.setChecked(False)
    page.table.sortItems(2, app.Qt.SortOrder.AscendingOrder)
    cells = {row.keyword: page.table.item(index, 2) for index, row in enumerate(page._visible())}
    assert list(cells)[:2] == [low.keyword, mixed.keyword]
    assert cells[low.keyword].text() == '20 미만'
    assert cells[mixed.keyword].text() == '120~129'
    assert cells[mixed.keyword].toolTip() == 'PC 120 · 모바일 < 10'
    assert cells[unmatched.keyword].text() == cells[missing.keyword].text() == '미확인'
    assert '일치하는 키워드' in cells[unmatched.keyword].toolTip()
    assert '모바일 값 누락' in cells[missing.keyword].toolTip()

    path = tmp_path / 'keywords.csv'
    keyword_ui.write_csv(path, page._visible())
    with path.open(encoding='utf-8-sig', newline='') as output:
        csv_rows = {row['키워드']: row for row in csv.DictReader(output)}
    assert csv_rows[mixed.keyword]['월간 검색량'] == '120~129'
    assert csv_rows[mixed.keyword]['모바일 검색량'] == '< 10'

    page.minimum_volume.setValue(120)
    page.maximum_volume.setValue(129)
    page.only_matching.setChecked(True)
    assert page._visible() == [mixed]
    page.minimum_volume.setValue(125)
    assert page._visible() == []
    page.minimum_volume.setValue(120)
    page.maximum_volume.setValue(125)
    assert page._visible() == []
    page.maximum_volume.setValue(129)
    page.maximum_competition.setValue(4.9)
    assert page._visible() == []


def test_monthly_volume_cap_persists_and_skips_blog_search(qtbot, monkeypatch, tmp_path, fake_credentials):
    database = tmp_path / "data" / "keywords.db"
    page = keyword_ui.KeywordPage(database, Mock())
    qtbot.addWidget(page)
    assert page.maximum_volume.text() == "제한 없음"
    page.maximum_volume.setValue(2000)
    settings = database.with_name("keyword_settings.json")
    assert json.loads(settings.read_text(encoding="utf-8"))["maximum_monthly_volume"] == 2000

    reopened = keyword_ui.KeywordPage(database, Mock())
    qtbot.addWidget(reopened)
    assert reopened.maximum_volume.value() == 2000
    reopened.only_matching.setChecked(False)
    reopened.term_edit.setPlainText("온천")
    monkeypatch.setattr(analysis, "related_keywords", lambda *_: {"keywordList": [
        {"relKeyword": "온천", "monthlyPcQcCnt": 1500, "monthlyMobileQcCnt": 501},
        {"relKeyword": "가족탕", "monthlyPcQcCnt": 1500, "monthlyMobileQcCnt": 500},
        {"relKeyword": "노천탕", "monthlyPcQcCnt": "< 10", "monthlyMobileQcCnt": 2001},
        {"relKeyword": "숙소", "monthlyPcQcCnt": 500},
    ]})
    search = Mock(return_value={"items": [], "total": 0})
    monkeypatch.setattr(analysis, "search_blog", search)
    reopened.start_button.click()
    qtbot.waitUntil(lambda: reopened.active_worker() is None)
    assert [call.args[0] for call in search.call_args_list] == ["가족탕", "숙소"]
    assert all(call.kwargs == {"start": 1, "display": 100, "sort": "date"} for call in search.call_args_list)
    assert {row.keyword for row in reopened._visible()} == {"가족탕", "숙소"}
    assert reopened.progress_bar.maximum() == 2

    reopened.maximum_volume.setValue(1)
    reopened.term_edit.setPlainText("온천")
    reopened.start_button.click()
    qtbot.waitUntil(lambda: reopened.active_worker() is None)
    assert search.call_count == 2
    assert "상한 이내의 후보가 없습니다" in reopened.status_label.text()
    reopened.maximum_volume.setValue(0)
    assert json.loads(settings.read_text(encoding="utf-8"))["maximum_monthly_volume"] == 0


def test_ai_mode_restores_model_and_analyzes_only_generated_candidates(qtbot, monkeypatch, tmp_path, fake_credentials):
    database = tmp_path / "keywords.db"
    settings = database.with_name("keyword_settings.json")
    settings.write_text('{"maximum_monthly_volume": 2000}', encoding="utf-8")
    page = keyword_ui.KeywordPage(database, Mock())
    qtbot.addWidget(page)
    assert not page.ai_enabled.isChecked()
    assert not page.ai_model.isEnabled()
    assert page.ai_guidance.isHidden()
    page.ai_enabled.setChecked(True)
    page.ai_model.setCurrentText("gpt-6.3-astra")

    reopened = keyword_ui.KeywordPage(database, Mock())
    qtbot.addWidget(reopened)
    assert reopened.ai_enabled.isChecked() and reopened.ai_model.isEnabled()
    assert reopened.ai_model.currentText() == "gpt-6.3-astra"
    assert reopened.maximum_volume.value() == 2000
    assert not reopened.ai_guidance.isHidden()
    guidance = '아이와 갈 만한 곳 위주로 추천해 주세요.\n"쇼핑" 주제는 빼 주세요.'
    reopened.ai_guidance.setPlainText(f"  {guidance}\n")

    words = ["나하 공항", "렌터카 셔틀", "북부 숙소", "아이랑 맛집", "겨울 수영", "나하 버스"]

    def run(args, **kwargs):
        assert args[args.index("--model") + 1] == "gpt-6.3-astra"
        assert args[args.index("--sandbox") + 1] == "read-only"
        assert json.loads(kwargs["input_text"].splitlines()[-1]) == {
            "seed": "오키나와", "guidance": guidance,
        }
        assert kwargs["cancel_event"] is not None
        output = Path(args[args.index("--output-last-message") + 1])
        output.write_text(json.dumps({"keywords": ["오키나와", *words, "나하공항", "쉼표,분리"]}), encoding="utf-8")
        return 0

    runner = Mock(side_effect=run)
    monkeypatch.setattr(ai.subprocess_runner, "run", runner)
    related = Mock(side_effect=[
        {"keywordList": [
            {"relKeyword": "나하공항", "monthlyPcQcCnt": 900, "monthlyMobileQcCnt": 1100},
            {"relKeyword": "렌터카셔틀", "monthlyPcQcCnt": 1000, "monthlyMobileQcCnt": 1001},
            {"relKeyword": "광범위한연관어", "monthlyPcQcCnt": 1000, "monthlyMobileQcCnt": 0},
        ]},
        {"keywordList": []},
    ])
    monkeypatch.setattr(analysis, "related_keywords", related)
    search = Mock(return_value={"items": [], "total": 0})
    monkeypatch.setattr(analysis, "search_blog", search)
    reopened.only_matching.setChecked(False)
    reopened.term_edit.setPlainText("오키나와")
    reopened.start_button.click()
    qtbot.waitUntil(lambda: reopened.active_worker() is None)

    runner.assert_called_once()
    assert [call.args[0] for call in related.call_args_list] == [",".join(words[:5]), words[5]]
    assert [call.args[0] for call in search.call_args_list] == [words[0], *words[2:]]
    assert [(reopened._results[word].pc, reopened._results[word].mobile) for word in ("나하 공항", "나하 버스")] == [
        (900, 1100), (None, None),
    ]
    assert "AI 후보 6개" in reopened.progress_log.toPlainText()
    reopened.ai_enabled.setChecked(False)
    assert not reopened.ai_model.isEnabled()
    assert reopened.ai_guidance.isHidden()
    assert json.loads(settings.read_text(encoding="utf-8")) == {
        "maximum_monthly_volume": 2000, "ai_enabled": False, "ai_model": "gpt-6.3-astra",
    }
    reopened.ai_enabled.setChecked(True)
    assert reopened.ai_guidance.toPlainText().strip() == guidance


def test_ai_login_failure_is_shown_without_starting_naver_analysis(qtbot, monkeypatch, tmp_path, fake_credentials):
    def run(_args, *, on_diagnostic_line, **kwargs):
        assert json.loads(kwargs["input_text"].splitlines()[-1]) == {"seed": "오키나와"}
        on_diagnostic_line("Not logged in", True)
        return 1

    monkeypatch.setattr(ai.subprocess_runner, "run", run)
    related = Mock()
    monkeypatch.setattr(analysis, "related_keywords", related)
    page = keyword_ui.KeywordPage(tmp_path / "keywords.db", Mock())
    qtbot.addWidget(page)
    page.ai_enabled.setChecked(True)
    page.term_edit.setPlainText("오키나와")
    page.start_button.click()
    qtbot.waitUntil(lambda: page.active_worker() is None)
    assert "Codex CLI 로그인이 필요합니다" in page.status_label.text()
    assert page.ai_model.isEnabled()
    related.assert_not_called()


def test_fixed_first_page_uses_numeric_title_count_and_no_direct_competition(
    qtbot, monkeypatch, tmp_path, fake_credentials,
):
    page = keyword_ui.KeywordPage(tmp_path / "keywords.db", Mock())
    qtbot.addWidget(page)
    page.term_edit.setPlainText("수원 오르골")
    monkeypatch.setattr(analysis, "related_keywords", lambda *_: {"keywordList": [
        {"relKeyword": "수원오르골", "monthlyPcQcCnt": 1200, "monthlyMobileQcCnt": 0},
    ]})
    day = datetime.now(timezone(timedelta(hours=9))).strftime("%Y%m%d")
    search = Mock(return_value={"total": 1200, "items": [
        {"link": str(index), "postdate": day, "title": "수원 오르골" if index < 12 else "오르골"}
        for index in range(100)
    ]})
    runner = Mock()
    monkeypatch.setattr(analysis, "search_blog", search)
    monkeypatch.setattr(ai.subprocess_runner, "run", runner)
    page.maximum_publications.setValue(12)
    page.start_button.click()
    qtbot.waitUntil(lambda: page.active_worker() is None)

    assert search.call_count == 1
    assert search.call_args.kwargs == {"start": 1, "display": 100, "sort": "date"}
    runner.assert_not_called()
    assert page.table.rowCount() == 1
    assert page.table.item(0, 3).text() == "12"
    assert page.table.item(0, 4).text() == "1.00%"
    page.maximum_publications.setValue(11)
    assert page.table.rowCount() == 0
    page.maximum_publications.setValue(12)
    page.maximum_competition.setValue(0.99)
    assert page.table.rowCount() == 0


def test_expand_both_sources_then_measure_only_selected_without_requerying_monthly_volume(
    qtbot, monkeypatch, tmp_path, fake_credentials,
):
    root = "다이소 겨울"
    glove = "다이소 겨울장갑"
    hat = "다이소 겨울모자"
    sock = "다이소 겨울양말"

    def ad_reply(hint, *_):
        if hint == root:
            words = [(root, 1600), (sock, 1800)]
        elif glove in hint.split(","):
            words = [(glove, 2500)]
        else:
            words = []
        return {"keywordList": [
            {"relKeyword": word, "monthlyPcQcCnt": volume, "monthlyMobileQcCnt": 0}
            for word, volume in words
        ]}

    ad = Mock(side_effect=ad_reply)
    suggest = Mock(side_effect=lambda word, _: [glove, hat] if word == root else [])
    day = datetime.now(timezone(timedelta(hours=9))).strftime("%Y%m%d")
    search = Mock(return_value={"total": 1, "items": [
        {"link": "glove", "postdate": day, "title": glove},
    ]})
    monkeypatch.setattr(analysis, "related_keywords", ad)
    monkeypatch.setattr(analysis, "autocomplete_keywords", suggest)
    monkeypatch.setattr(analysis, "search_blog", search)
    enqueue = Mock()
    database = tmp_path / "keywords.db"
    page = keyword_ui.KeywordPage(database, enqueue)
    qtbot.addWidget(page)
    page.term_edit.setPlainText(root)
    page.discover_button.click()
    qtbot.waitUntil(lambda: page.active_worker() is None)

    assert suggest.call_args_list[0].args[0] == root
    search.assert_not_called()
    assert [call.args[0] for call in fake_credentials.call_args_list] == ["ad"]
    rows = {row.keyword: index for index, row in enumerate(page._visible())}
    assert set(rows) == {root, glove, hat, sock}
    assert page.table.item(rows[glove], 2).text() == "2,500"
    assert page.table.item(rows[hat], 2).text() == "미확인"
    assert page.table.item(rows[hat], 3).text() == "미조회"
    assert not page.measure_button.isEnabled()
    assert not page._selected()
    page.table.item(rows[glove], 0).setCheckState(app.Qt.CheckState.Checked)
    assert page.measure_button.isEnabled()
    assert not page.save_button.isEnabled()
    assert not page.queue_button.isEnabled()
    page._save_or_delete()
    page._queue_selected()
    assert not database.exists()
    enqueue.assert_not_called()

    ad_calls = ad.call_count
    page.measure_button.click()
    qtbot.waitUntil(lambda: page.active_worker() is None)

    assert [call.args[0] for call in fake_credentials.call_args_list] == ["ad", "search"]
    assert ad.call_count == ad_calls
    assert search.call_count == 1 and search.call_args.args[0] == glove
    assert search.call_args.kwargs == {"start": 1, "display": 100, "sort": "date"}
    rows = {row.keyword: index for index, row in enumerate(page._visible())}
    assert page.table.item(rows[glove], 3).text() == "1"
    assert page.table.item(rows[glove], 4).text() == "0.04%"
    assert page.table.item(rows[hat], 3).text() == "미조회"
    assert page.save_button.isEnabled()


def test_failed_selected_candidate_can_retry_without_reexpansion(qtbot, monkeypatch, tmp_path, fake_credentials):
    page = keyword_ui.KeywordPage(tmp_path / "keywords.db", Mock())
    qtbot.addWidget(page)
    word = "겨울 장갑"
    candidate = analysis.KeywordResult(word, word, word, pc=2000, mobile=0, status="unmeasured",
                                       discovery_sources=["네이버 자동완성"])
    page._results[word] = candidate
    page._render()
    search = Mock(side_effect=[analysis.ApiError("network"), {"total": 0, "items": []}])
    monkeypatch.setattr(analysis, "search_blog", search)
    page.table.item(0, 0).setCheckState(app.Qt.CheckState.Checked)

    page.measure_button.click()
    qtbot.waitUntil(lambda: page.active_worker() is None)

    assert page.table.item(0, 3).text() == "미확인"
    assert page.measure_button.isEnabled()
    assert not page.queue_button.isEnabled()
    page.measure_button.click()
    qtbot.waitUntil(lambda: page.active_worker() is None)

    assert [call.args[0] for call in search.call_args_list] == [word, word]
    assert page.table.item(0, 3).text() == "0"
    assert not page.measure_button.isEnabled()


def test_missing_settings_and_stale_updates(window, monkeypatch):
    monkeypatch.setattr(credentials, "load_credentials", lambda service: ("one", "two") if service == "search" else None)
    navigate(window, "키워드 분석")
    page = window.keyword_page
    page.start_button.click()
    assert "대표 키워드" in page.feedback.text()
    page.term_edit.setPlainText("온천,여행")
    page.start_button.click()
    assert "네이버 검색광고" in page.feedback.text()
    assert page.active_worker() is None
    page._accept_result(0, result("폐기할 결과", 1000, 1, 1))
    assert page.table.rowCount() == 0
    assert page.term_edit.toPlainText() == "온천,여행"
    navigate(window, "설정")
    assert window.pages.currentWidget() is window.shopping_pages.settings_page


def test_keyword_batch_and_live_additions_run_in_submission_order(qtbot, monkeypatch, tmp_path, fake_credentials):
    entered, release = Event(), Event()
    terms = []

    def discover(term, search, ad, cancel, *, on_result, on_progress, maximum_volume, candidates):
        terms.append(term)
        if term == "첫 번째":
            entered.set()
            assert release.wait(5)
        on_result(result(term, 1000, 1, 2))

    monkeypatch.setattr(analysis, "analyze", discover)
    page = keyword_ui.KeywordPage(tmp_path / "keywords.db", Mock())
    qtbot.addWidget(page)
    page.term_edit.setPlainText(" 첫 번째\n\n두 번째,세 번째")
    page.start_button.click()
    try:
        qtbot.waitUntil(entered.is_set)
        assert page.start_button.isEnabled()
        assert page.pending_list.toPlainText() == "두 번째\n세 번째"
        assert "첫 번째" in page.status_label.text()
        page.term_edit.setPlainText("첫 번째\n두 번째\n네 번째\n네 번째")
        page.start_button.click()
        assert page.pending_list.toPlainText() == "두 번째\n세 번째\n네 번째"
    finally:
        release.set()
        qtbot.waitUntil(lambda: page.active_worker() is None)
    assert terms == ["첫 번째", "두 번째", "세 번째", "네 번째"]
    assert {row.keyword for row in page._visible()} == set(terms)
    assert page.pending_panel.isHidden()


def test_keyword_stop_preserves_waiting_terms_for_resume(qtbot, monkeypatch, tmp_path, fake_credentials):
    entered = Event()
    terms = []

    def discover(term, search, ad, cancel, *, on_result, on_progress, maximum_volume, candidates):
        terms.append(term)
        if term == "온천":
            entered.set()
            assert cancel.wait(5)
        else:
            on_result(result(term, 1000, 1, 2))

    monkeypatch.setattr(analysis, "analyze", discover)
    page = keyword_ui.KeywordPage(tmp_path / "keywords.db", Mock())
    qtbot.addWidget(page)
    page.term_edit.setPlainText("온천\n여행")
    page.start_button.click()
    try:
        qtbot.waitUntil(entered.is_set)
    finally:
        page.stop_button.click()
        qtbot.waitUntil(lambda: page.active_worker() is None)
    assert terms == ["온천"]
    assert page.pending_list.toPlainText() == "여행"
    assert not page.resume_button.isHidden()
    page.resume_button.click()
    qtbot.waitUntil(lambda: page.active_worker() is None)
    assert terms == ["온천", "여행"]
    assert page.pending_panel.isHidden()


@pytest.mark.parametrize("writing_first", [True, False])
def test_independent_keyword_stop_and_simultaneous_close(window, qtbot, monkeypatch, fake_credentials, writing_first):
    writing_started, keyword_started, style_started = Event(), Event(), Event()
    writing_cancelled, keyword_cancelled, style_cancelled = Event(), Event(), Event()
    release_writing, release_keyword, release_style = Event(), Event(), Event()

    def generate(context, *, on_step, cancel_event):
        writing_started.set()
        assert cancel_event.wait(5)
        writing_cancelled.set()
        assert release_writing.wait(5)
        return {"steps": {"generate": {"status": "canceled"}}}

    def discover(term, search, ad, cancel, *, on_result, on_progress, maximum_volume, candidates):
        on_progress(0, 2)
        on_result(result("온천 여행", 1000, 10, 50))
        on_progress(1, 2)
        keyword_started.set()
        assert cancel.wait(5)
        keyword_cancelled.set()
        assert release_keyword.wait(5)

    def learn(url, *, on_progress, cancel_event):
        style_started.set()
        assert cancel_event.wait(5)
        style_cancelled.set()
        assert release_style.wait(5)
        raise blog_style.BlogStyleCancelled()

    monkeypatch.setattr(app.pipeline, "run_pipeline", generate)
    monkeypatch.setattr(analysis, "analyze", discover)
    monkeypatch.setattr(blog_style, "analyze_blog_style", learn)
    question = Mock(side_effect=[app.QMessageBox.StandardButton.No, app.QMessageBox.StandardButton.Yes])
    monkeypatch.setattr(app.QMessageBox, "question", question)
    window.show()
    page = window.keyword_page
    queue = window.job_queue

    def start_writing():
        queue.enqueue(app.PipelineContext(keyword="작성 작업"), "작성 작업")
        qtbot.waitUntil(writing_started.is_set)

    try:
        if writing_first:
            start_writing()
        navigate(window, "키워드 발굴")
        assert window.log_panel.parentWidget() is page.writing_panel
        assert window.log_panel.isVisible()
        page.term_edit.setPlainText("온천")
        page.start_button.click()
        qtbot.waitUntil(keyword_started.is_set)
        if not writing_first:
            start_writing()
        navigate(window, "작업 진행 현황")
        assert window.log_panel.parentWidget() is window.progress_page
        assert window.log_panel.isVisible()
        page.cancel_analysis()
        release_keyword.set()
        qtbot.waitUntil(lambda: page.active_worker() is None)
        assert "중지됨" in page.status_label.text()
        assert not writing_cancelled.is_set()
        qtbot.waitUntil(lambda: page.table.rowCount() == 1)

        keyword_started.clear()
        keyword_cancelled.clear()
        release_keyword.clear()
        page.term_edit.setPlainText("온천")
        page.start_button.click()
        qtbot.waitUntil(keyword_started.is_set)
        style = window.blog_style_page
        style.url_edit.setText("https://blog.example/")
        style.start_button.click()
        qtbot.waitUntil(style_started.is_set)
        assert not window.close()
        assert not any(flag.is_set() for flag in (writing_cancelled, keyword_cancelled, style_cancelled))
        assert not window.close()
        qtbot.waitUntil(lambda: all(flag.is_set() for flag in (writing_cancelled, keyword_cancelled, style_cancelled)))
        release_style.set()
        release_writing.set()
        qtbot.waitUntil(lambda: style.active_worker() is None and not queue.active_workers())
        assert window.isVisible()
        assert not window.close()
        assert question.call_count == 2
        release_keyword.set()
        qtbot.waitUntil(lambda: not window.isVisible())
        assert page.active_worker() is None
        assert [job.label for job in queue.pending_jobs()] == ["작성 작업"]
    finally:
        release_style.set()
        release_writing.set()
        release_keyword.set()
        page.cancel_analysis()
        window.blog_style_page.cancel_analysis()
        queue.cancel_current()
        qtbot.waitUntil(lambda: page.active_worker() is None and window.blog_style_page.active_worker() is None
                        and not queue.active_workers())


def test_keyword_queue_settings_cancel_retry_and_restore(window, monkeypatch):
    queue = window.job_queue
    queue.enqueue(app.PipelineContext(keyword="중복 키워드", account_id="same"), "다른 표시명", auto_start=False)
    queue.enqueue(app.PipelineContext(keyword="다른 계정", account_id="other"), "다른 계정", auto_start=False)
    monkeypatch.setattr(app.pipeline, "default_account_id", lambda: "same")
    started = Mock()
    monkeypatch.setattr(queue, "_start_next_if_idle", started)
    mode = app.QDialog.DialogCode.Rejected

    def review(dialog):
        assert dialog.bulk_mode_checkbox.isChecked()
        assert dialog.bulk_keyword_edit.isReadOnly()
        assert "표의 표시 순서대로" in dialog.layout().itemAt(0).widget().text()
        assert "자동으로 실행" in dialog.layout().itemAt(0).widget().text()
        return mode

    monkeypatch.setattr(app.TaskEditDialog, "exec", review)
    words = ["추가 성공", "  중복   키워드", "다른 계정", "추가 실패"]
    assert window._enqueue_keywords(words) is None
    assert len(queue.pending_jobs()) == 2
    mode = app.QDialog.DialogCode.Accepted
    original = app.pipeline.save_queue_state
    injected = True

    def save(tasks):
        if injected and tasks[-1].keyword == "추가 실패":
            raise OSError("가짜 저장 실패")
        original(tasks)

    monkeypatch.setattr(app.pipeline, "save_queue_state", save)
    assert window._enqueue_keywords(words) == ("대기열 추가 2건 · 중복 1건 · 실패 1건", {"추가 실패"})
    assert len(queue.pending_jobs()) == 4
    injected = False
    assert window._enqueue_keywords(words) == ("대기열 추가 1건 · 중복 3건 · 실패 0건", set())
    assert len({job.context.checkpoint_id for job in queue.pending_jobs()}) == 5
    started.assert_not_called()
    restored = app.JobQueueManager()
    restored.restore()
    assert [job.context.keyword for job in restored.pending_jobs()] == [
        "중복 키워드", "다른 계정", "추가 성공", "다른 계정", "추가 실패",
    ]
    assert not restored.active_workers()


def test_keyword_enqueue_during_active_writing_runs_in_queue_order(window, qtbot, monkeypatch):
    started = Event()
    release = Event()
    written = []

    def generate(context, *, on_step, cancel_event):
        written.append(context.keyword)
        if len(written) == 1:
            started.set()
            assert release.wait(5)
        return {"steps": {"generate": {"status": "success"}}}

    monkeypatch.setattr(app.pipeline, "run_pipeline", generate)
    monkeypatch.setattr(app.TaskEditDialog, "exec", lambda _: app.QDialog.DialogCode.Accepted)
    queue = window.job_queue
    queue.enqueue(app.PipelineContext(keyword="진행 중"), "진행 중")
    try:
        qtbot.waitUntil(started.is_set)
        assert window._enqueue_keywords(["진행   중", "다음 작업"]) == ("대기열 추가 1건 · 중복 1건 · 실패 0건", set())
        assert written == ["진행 중"]
        assert [job.context.keyword for job in queue.pending_jobs()] == ["다음 작업"]
    finally:
        release.set()
        qtbot.waitUntil(lambda: queue.current_job() is None)
    assert written == ["진행 중", "다음 작업"]
