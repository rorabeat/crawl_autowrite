"""Editor failure handling without opening the user's Chrome or saving a draft."""

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, call

import pytest
from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeoutError


@pytest.fixture
def editor(monkeypatch):
    path = Path(__file__).parents[1] / 'source' / 'NaverAutoWrite' / 'editor.py'
    monkeypatch.syspath_prepend(str(path.parent))
    monkeypatch.setitem(sys.modules, 'naver_login', SimpleNamespace(DEFAULT_TIMEOUT_MS=30_000))
    spec = importlib.util.spec_from_file_location('editor_recovery_test', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_open_editor_rechecks_late_popups_before_marking_editor_ready(editor, monkeypatch):
    page = MagicMock()
    frame = page.frame_locator.return_value
    title = MagicMock()
    title.click.side_effect = [PlaywrightTimeoutError('intercepts pointer events'), None]
    body = MagicMock()
    frame.locator.side_effect = {editor.TITLE_SECTION_SELECTOR: title, '.se-section-text:visible': body}.__getitem__
    recovery = MagicMock()
    monkeypatch.setattr(editor, '_dismiss_draft_recovery_popup', recovery)
    monkeypatch.setattr(editor, '_dismiss_optional_popups', MagicMock())

    assert editor.open_editor(page, 'example') is frame

    page.goto.assert_called_once()
    assert recovery.call_args_list == [call(frame), call(frame)]
    assert title.click.call_args_list == [call(trial=True, timeout=3000), call(trial=True, timeout=10000)]
    body.first.wait_for.assert_called_once_with(state='visible', timeout=10000)


@pytest.mark.parametrize('failed_stage', ['글쓰기 페이지 이동', '글쓰기 프레임 표시 대기',
                                          '제목 영역 조작 대기', '본문 영역 표시 대기'])
def test_open_editor_reopens_same_page_after_preparation_timeout(editor, monkeypatch, capsys, failed_stage):
    page = MagicMock()
    page.is_closed.return_value = False
    frame = page.frame_locator.return_value
    title = frame.locator(editor.TITLE_SECTION_SELECTOR)
    body = frame.locator('.se-section-text:visible').first
    monkeypatch.setattr(editor, '_dismiss_draft_recovery_popup', MagicMock())
    monkeypatch.setattr(editor, '_dismiss_optional_popups', MagicMock())
    failing_check = {
        '글쓰기 페이지 이동': page.goto,
        '글쓰기 프레임 표시 대기': page.wait_for_selector,
        '제목 영역 조작 대기': title.click,
        '본문 영역 표시 대기': body.wait_for,
    }[failed_stage]
    timeouts = 4 if failing_check is title.click else 2
    failing_check.side_effect = [PlaywrightTimeoutError('preparation timeout')] * timeouts + [None]

    assert editor.open_editor(page, 'example') is frame

    url = editor.WRITE_URL_TEMPLATE.format(blog_id='example')
    assert page.goto.call_args_list == [call(url)] * 3
    page.close.assert_not_called()
    assert all(entry.kwargs['trial'] for entry in title.click.call_args_list)
    log = capsys.readouterr().out
    assert f'시도=1/3, 단계={failed_stage}' in log
    assert f'시도=2/3, 단계={failed_stage}' in log
    assert '에디터 준비 완료 - 시도=3/3' in log


@pytest.mark.parametrize(('error', 'page_closed', 'expected_attempts'), [
    (PlaywrightTimeoutError, False, 3),
    (PlaywrightTimeoutError, True, 1),
    (PlaywrightError, False, 1),
])
def test_open_editor_stops_when_reopening_is_exhausted_or_unavailable(
    editor, monkeypatch, capsys, error, page_closed, expected_attempts,
):
    page = MagicMock()
    page.is_closed.return_value = page_closed
    frame = page.frame_locator.return_value
    title = frame.locator(editor.TITLE_SECTION_SELECTOR)
    title.click.side_effect = error('title unavailable')
    monkeypatch.setattr(editor, '_dismiss_draft_recovery_popup', MagicMock())
    monkeypatch.setattr(editor, '_dismiss_optional_popups', MagicMock())

    with pytest.raises(editor.EditorError, match=rf'제목 영역 조작 대기, 시도 {expected_attempts}/3'):
        editor.open_editor(page, 'example')

    assert page.goto.call_count == expected_attempts
    assert all(entry.kwargs['trial'] for entry in title.click.call_args_list)
    page.close.assert_not_called()
    assert capsys.readouterr().out.count('에디터 준비 실패') == expected_attempts


@pytest.mark.parametrize('failed_stage', ['제목 영역 클릭', '제목 타이핑', '제목 반영 확인'])
def test_title_diagnostics_distinguish_failures_without_logging_title(editor, capsys, failed_stage):
    frame = MagicMock()
    title = frame.locator.return_value
    title.inner_text.return_value = '누락된 글자'
    if failed_stage == '제목 영역 클릭':
        title.click.side_effect = PlaywrightTimeoutError('intercepts pointer events: PRIVATE_TITLE')
    elif failed_stage == '제목 타이핑':
        title.type.side_effect = PlaywrightTimeoutError('PRIVATE_TITLE')

    with pytest.raises(editor.EditorError, match=failed_stage):
        editor.input_title(frame, 'PRIVATE_TITLE')

    log = capsys.readouterr().out
    assert f'단계={failed_stage}' in log
    assert 'PRIVATE_TITLE' not in log


def test_body_timeout_identifies_block_without_leaking_content(editor, monkeypatch, capsys, tmp_path):
    section = MagicMock()
    section.type.side_effect = PlaywrightTimeoutError('element is not editable: PRIVATE_BODY')
    monkeypatch.setattr(editor, '_current_text_section', lambda _: section)
    parsed = SimpleNamespace(body_lines=['', 'PRIVATE_BODY'], images=[])

    with pytest.raises(editor.EditorError, match='본문 입력 시간 초과 .*문단 입력'):
        editor.input_body(MagicMock(), parsed, tmp_path)

    log = capsys.readouterr().out
    assert '진단: 본문 세부 단계 시작 - 단계=블록 2 문단 입력' in log
    assert '입력 영역이 편집 불가' in log
    assert 'PRIVATE_BODY' not in log
    section.press.assert_not_called()


@pytest.mark.parametrize('attached_on_last_attempt', [True, False])
def test_body_retries_image_twice_and_continues(editor, monkeypatch, capsys, tmp_path, attached_on_last_attempt):
    frame = MagicMock()
    section = MagicMock()
    monkeypatch.setattr(editor, '_current_text_section', lambda _: section)
    timeout = PlaywrightTimeoutError('photo button unavailable')
    upload = MagicMock(side_effect=[timeout, timeout, True if attached_on_last_attempt else timeout, True])
    monkeypatch.setattr(editor, 'upload_image', upload)
    parsed = SimpleNamespace(
        body_lines=['![first](first.png)', '다음 문단', '![second](second.png)'],
        images=[SimpleNamespace(path=name, is_local=True) for name in ('first.png', 'second.png')],
    )

    assert editor.input_body(frame, parsed, tmp_path) == []
    assert upload.call_args_list == [call(frame, str(tmp_path / 'first.png'))] * 3 + [
        call(frame, str(tmp_path / 'second.png')),
    ]
    section.type.assert_called_once_with('다음 문단', delay=editor.BODY_TEXT_TYPE_DELAY_MS)
    assert section.press.call_count == 2 + int(attached_on_last_attempt)
    assert ('이미지 첨부 생략 - 블록=1' in capsys.readouterr().out) == (not attached_on_last_attempt)


def test_uncertain_upload_reopens_before_retry_and_skips_after_third_failure(editor, monkeypatch, capsys, tmp_path):
    frame = MagicMock()
    upload = MagicMock(side_effect=editor.UploadConfirmationTimeout('photo still processing'))
    monkeypatch.setattr(editor, 'upload_image', upload)
    parsed = SimpleNamespace(
        body_lines=['![first](first.png)', '다음 문단'],
        images=[SimpleNamespace(path='first.png', is_local=True)],
    )
    failures = {}
    for attempt in range(1, 4):
        with pytest.raises(editor.ImageUploadTimeout):
            editor.input_body(frame, parsed, tmp_path, image_failures=failures)
        assert upload.call_count == attempt

    assert editor.input_body(frame, parsed, tmp_path, image_failures=failures) == []
    assert upload.call_count == 3
    assert '이미지 첨부 생략 - 블록=1' in capsys.readouterr().out


@pytest.mark.parametrize('menu_stays_open', [True, False])
def test_quotation_retries_option_readiness_and_continues_body(
    editor, monkeypatch, capsys, tmp_path, menu_stays_open,
):
    frame = MagicMock()
    selectors = {}
    frame.locator.side_effect = lambda selector: selectors.setdefault(selector, MagicMock())
    section = MagicMock()
    monkeypatch.setattr(editor, '_current_text_section', lambda _: section)
    monkeypatch.setattr(editor, '_exit_quotation_block', MagicMock())
    trigger = frame.locator(editor.QUOTATION_TRIGGER_SELECTOR + ':visible').first
    option = frame.locator(editor.QUOTATION_LINE_OPTION_SELECTOR + ':visible')
    option.is_visible.side_effect = [False, menu_stays_open]
    option.click.side_effect = [PlaywrightTimeoutError('element is not visible'), None, None]
    quotations = frame.locator(editor.QUOTATION_COMPONENT_SELECTOR)
    quotations.count.return_value = 2
    parsed = SimpleNamespace(body_lines=['이전 문단', '', '## 가격', '', '다음 문단'], images=[])

    editor.input_body(frame, parsed, tmp_path)

    assert '블록 3 소제목 인용구 재시도 - 단계=옵션 조작 가능 대기' in capsys.readouterr().out
    assert trigger.click.call_count == (1 if menu_stays_open else 2)
    assert [call.kwargs.get('trial', False) for call in option.click.call_args_list] == [True, True, False]
    quotations.nth.assert_called_once_with(2)
    quotations.nth.return_value.wait_for.assert_called_once()
    editor._exit_quotation_block.assert_called_once_with(frame)
    assert [call.args[0] for call in section.type.call_args_list] == ['이전 문단', '가격', '다음 문단']


def test_quotation_menu_timeout_keeps_heading_and_rest_of_body(editor, monkeypatch, tmp_path):
    frame = MagicMock()
    selectors = {}
    frame.locator.side_effect = lambda selector: selectors.setdefault(selector, MagicMock())
    section = MagicMock()
    monkeypatch.setattr(editor, '_current_text_section', lambda _: section)
    trigger = frame.locator(editor.QUOTATION_TRIGGER_SELECTOR + ':visible').first
    trigger.click.side_effect = PlaywrightTimeoutError('quotation menu click timed out')
    option = frame.locator(editor.QUOTATION_LINE_OPTION_SELECTOR + ':visible')
    option.is_visible.return_value = False
    parsed = SimpleNamespace(body_lines=['이전 문단', '## 가격', '다음 문단'], images=[])

    editor.input_body(frame, parsed, tmp_path)

    assert trigger.click.call_count == 2
    option.click.assert_not_called()
    assert [call.args[0] for call in section.type.call_args_list] == ['이전 문단', '가격', '다음 문단']


@pytest.mark.parametrize('insertion_confirmed', [True, False])
def test_quotation_click_timeout_checks_insertion_without_clicking_twice(editor, capsys, insertion_confirmed):
    frame = MagicMock()
    selectors = {}
    frame.locator.side_effect = lambda selector: selectors.setdefault(selector, MagicMock())
    option = frame.locator(editor.QUOTATION_LINE_OPTION_SELECTOR + ':visible')
    option.is_visible.return_value = True
    option.click.side_effect = [None, PlaywrightTimeoutError('intercepts pointer events: PRIVATE_BODY')]
    quotations = frame.locator(editor.QUOTATION_COMPONENT_SELECTOR)
    quotations.count.return_value = 2
    new_quotation = quotations.nth.return_value

    if insertion_confirmed:
        editor._apply_quotation_line(frame, 20)
    else:
        new_quotation.wait_for.side_effect = PlaywrightTimeoutError('insertion not seen')
        with pytest.raises(editor.EditorError, match='블록 20 소제목 인용구 옵션 클릭'):
            editor._apply_quotation_line(frame, 20)
        log = capsys.readouterr().out
        assert '다른 요소가 마우스 조작을 가림' in log
        assert 'PRIVATE_BODY' not in log

    assert [call.kwargs.get('trial', False) for call in option.click.call_args_list] == [True, False]
    quotations.nth.assert_called_once_with(2)
    new_quotation.wait_for.assert_called_once()


@pytest.mark.parametrize('result', ['inserted', 'click_timeout_saved', 'click_timeout_unconfirmed', 'popup_stuck'])
def test_link_readiness_retry_does_not_submit_twice(editor, monkeypatch, capsys, result):
    selectors = {}
    frame = MagicMock()
    frame.locator.side_effect = lambda selector: selectors.setdefault(selector, MagicMock())
    monkeypatch.setattr(editor, '_select_text_occurrence', lambda *_: True)
    confirm = frame.locator(editor.LINK_CONFIRM_BUTTON_SELECTOR + ':visible:enabled')
    confirm.click.side_effect = [PlaywrightTimeoutError('overlay intercepts pointer events'), None,
                                 None if result == 'inserted' else PlaywrightTimeoutError('click timeout')]
    cards = frame.locator(editor.LINK_CARD_SELECTOR)
    cards.count.return_value = 2
    cards.nth.return_value.is_visible.return_value = result == 'click_timeout_saved'
    url_input = frame.locator(editor.LINK_URL_INPUT_SELECTOR)
    url_input.input_value.return_value = 'https://example.test/private'
    unconfirmed = result in ('click_timeout_unconfirmed', 'popup_stuck')
    url_input.is_visible.return_value = unconfirmed
    if result == 'popup_stuck':
        close_button = frame.locator(editor.LINK_POPUP_CLOSE_BUTTON_SELECTOR + ':visible')
        close_button.click.side_effect = PlaywrightTimeoutError('popup did not close')
        close_button.wait_for.side_effect = PlaywrightTimeoutError('popup stayed visible')

    inserted = editor._apply_link(frame, 'link', 0, 'https://example.test/private', link_number=3)

    assert inserted == (not unconfirmed)
    assert [call.kwargs.get('trial', False) for call in confirm.click.call_args_list] == [True, True, False]
    cards.nth.assert_called_once_with(2)
    if result == 'inserted':
        cards.nth.return_value.wait_for.assert_called_once()
    log = capsys.readouterr().out
    assert '링크 확인 버튼 대기 재시도' in log
    assert ('링크 미적용 또는 결과 불명' in log) == unconfirmed
    assert ('링크 팝업 정리 실패' in log) == (result == 'popup_stuck')
    assert '/private' not in log


def test_body_inserts_first_card_per_source_and_preserves_other_sources(editor, monkeypatch, tmp_path):
    section = MagicMock()
    monkeypatch.setattr(editor, '_current_text_section', lambda _: section)
    insert = MagicMock(return_value=True)
    monkeypatch.setattr(editor, '_apply_link', insert)
    parsed = SimpleNamespace(body_lines=[
        '[공식 안내](https://example.test/)',
        '[같은 주소](https://EXAMPLE.test:443)',
        '[다른 일정](https://example.test/?date=25)',
        '- [오박사 쿠폰 모음](https://www.okinawaobaksa.com/coupon/search/)',
        '- [오박사 매장 쿠폰](https://okinawaobaksa.com/coupon/detail/?coupon_id=52)',
    ], images=[])

    inserted = editor.input_body(MagicMock(), parsed, tmp_path)

    assert inserted == ['https://www.okinawaobaksa.com/coupon/search/', 'https://example.test/?date=25',
                        'https://example.test/']
    assert [call.args[1:3] for call in insert.call_args_list] == [('바로가기', 2), ('바로가기', 1), ('바로가기', 0)]
    assert [call.args[0] for call in section.type.call_args_list] == [
        '공식 안내', '바로가기', '다른 일정', '바로가기', '오박사 쿠폰 모음', '바로가기']


def test_pdf_excluded_before_typing_or_opening_links(editor, monkeypatch, tmp_path):
    section = MagicMock()
    monkeypatch.setattr(editor, '_current_text_section', lambda _: section)
    insert = MagicMock(return_value=True)
    monkeypatch.setattr(editor, '_apply_link', insert)
    parsed = SimpleNamespace(body_lines=[
        '- [층별 안내 (PDF)](https://example.test/guide.PDF?lang=ko#page=2)',
        'https://example.test/map.pdf',
        '1. **[국세청 안내](https://example.test/tax%2Epdf)**',
        '- [일반 쿠폰](https://example.test/coupon)',
    ], images=[])
    frame = MagicMock()
    assert editor.input_body(frame, parsed, tmp_path) == ['https://example.test/coupon']
    assert [c.args[0] for c in section.type.call_args_list] == ['일반 쿠폰', '바로가기']
    insert.assert_called_once()
    frame.owner.page.keyboard.press.assert_not_called()


def test_pdf_in_prose_preserves_sentence_and_other_link(editor):
    source = '자세한 [층별 안내](https://example.test/a.pdf)는 [매장](https://example.test/)에서 확인하세요.'
    assert editor.deduplicate_source_links(source) == '자세한 층별 안내는 [매장](https://example.test/)에서 확인하세요.'


def test_duplicate_citation_drops_only_the_link_in_prose(editor):
    source = (
        "- [오박사 안내](https://www.okinawaobaksa.com/coupon/search/)\n"
        "자세한 설명은 [쿠폰 안내](https://okinawaobaksa.com/coupon/detail/?coupon_id=52)를 참고하세요.\n"
        "![사진](https://okinawaobaksa.com/example.jpg)\n"
    )
    result = editor.deduplicate_source_links(source)
    assert "자세한 설명은 쿠폰 안내를 참고하세요." in result
    assert result.count("/coupon/") == 1
    assert "![사진](https://okinawaobaksa.com/example.jpg)" in result


@pytest.mark.parametrize("case", ["source", "unheaded", "prose", "affiliate", "uncertain", "cleanup_failed"])
def test_body_handles_link_failure_in_the_same_tab(editor, monkeypatch, tmp_path, case):
    frame = MagicMock()
    section = MagicMock()
    monkeypatch.setattr(editor, '_current_text_section', lambda _: section)
    insert = MagicMock(side_effect=[False if case == "uncertain" else None, True])
    cleanup = MagicMock(return_value=case != "cleanup_failed")
    monkeypatch.setattr(editor, '_apply_link', insert)
    monkeypatch.setattr(editor, '_remove_failed_link', cleanup)
    url = 'https://naver.me/affiliate' if case == "affiliate" else 'https://bad.test/'
    failed = f'[실패 출처]({url})'
    parsed = SimpleNamespace(body_lines=[
        '참고할 글' if case == "unheaded" else '출처', '[정상 출처](https://good.test/)',
        f'앞 문장 {failed} 뒤 문장' if case == "prose" else failed,
    ], images=[])
    if case in {"affiliate", "uncertain"}:
        with pytest.raises(editor.LinkInsertionError, match='2번'):
            editor.input_body(frame, parsed, tmp_path)
        assert [entry.args[3] for entry in insert.call_args_list] == [url]
        cleanup.assert_not_called()
    else:
        assert editor.input_body(frame, parsed, tmp_path) == ['https://good.test/']
        cleanup.assert_called_once_with(frame, 1, "실패 출처", link_number=2)
        if case == "prose":
            typed = [entry.args[0] for entry in section.type.call_args_list]
            assert all(word in typed for word in ['앞 문장 ', '실패 출처', ' 뒤 문장'])
        assert [entry.args[3] for entry in insert.call_args_list] == [url, 'https://good.test/']


@pytest.mark.parametrize('visible_control', [None, 'input', 'close'])
def test_explicit_link_preview_failure_does_not_submit_or_retry(editor, monkeypatch, capsys, visible_control):
    selectors = {}
    frame = MagicMock()
    frame.locator.side_effect = lambda selector: selectors.setdefault(selector, MagicMock())
    monkeypatch.setattr(editor, '_select_text_occurrence', lambda *_: True)
    url = 'https://bad.test/'
    url_input = frame.locator(editor.LINK_URL_INPUT_SELECTOR)
    url_input.input_value.return_value = url
    close_button = frame.locator(editor.LINK_POPUP_CLOSE_BUTTON_SELECTOR + ':visible')
    if visible_control:
        control = url_input if visible_control == 'input' else close_button
        control.wait_for.side_effect = PlaywrightTimeoutError('popup stayed open')
    frame.get_by_text.return_value.first.is_visible.return_value = True
    confirm = frame.locator(editor.LINK_CONFIRM_BUTTON_SELECTOR + ':visible:enabled')
    confirm.is_visible.return_value = False

    assert editor._apply_link(frame, '바로가기', 0, url) is (False if visible_control else None)
    frame.locator(editor.LINK_SEARCH_BUTTON_SELECTOR).click.assert_called_once()
    close_button.click.assert_called_once()
    confirm.click.assert_not_called()
    assert ('링크 팝업 닫힘 확인' in capsys.readouterr().out) == (visible_control is None)


@pytest.mark.parametrize("miss_drag", [False, True])
def test_remove_failed_source_in_chromium(editor, capsys, monkeypatch, miss_drag):
    if miss_drag:
        monkeypatch.setattr(editor, "_drag_text_range", lambda *_: False)
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        if not Path(pw.chromium.executable_path).exists():
            pytest.skip('local Chromium unavailable')
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_content('<iframe width="700" height="360"></iframe>')
        page.frames[1].set_content("""
            <div class="se-section-text" contenteditable="true">
                <p class="se-text-paragraph">본문 바로가기 안내</p>
                <p class="se-text-paragraph">같은 출처 이름</p>
                <p class="se-text-paragraph">바로가기</p>
                <p class="se-text-paragraph"><b>같은 출처</b> 이름</p>
                <p class="se-text-paragraph">바로가기</p>
                <p class="se-text-paragraph">남은 출처</p>
                <p class="se-text-paragraph">바로가기</p>
            </div>
            <div class="se-component se-oglink"><a href="/kept">기존 카드</a></div>
            <script>
                window.deletionCount = 0;
                document.addEventListener('keydown', event => {
                    if (event.key !== 'Backspace') return;
                    window.deletionCount++;
                    if (window.blockDeletion) event.preventDefault();
                });
            </script>
        """)
        frame = page.frame_locator('iframe')
        body = frame.locator('body')
        assert not editor._remove_failed_link(frame, 2, '다른 출처', link_number=2)
        assert body.evaluate('() => deletionCount') == 0
        assert '단계=삭제 대상 식별' in capsys.readouterr().out

        assert editor._remove_failed_link(frame, 2, '같은 출처 이름', link_number=2)
        assert [text for text in frame.locator('.se-text-paragraph').all_text_contents() if text.strip()] == [
            '본문 바로가기 안내', '같은 출처 이름', '바로가기', '남은 출처', '바로가기',
        ]
        assert frame.locator(editor.LINK_CARD_SELECTOR).count() == 1
        assert body.evaluate('() => deletionCount') == 1

        body.evaluate('() => { window.blockDeletion = true; }')
        assert not editor._remove_failed_link(frame, 2, '남은 출처', link_number=3)
        assert '단계=삭제 결과 확인' in capsys.readouterr().out
        assert body.evaluate('() => deletionCount') == 2
        browser.close()


def test_link_refuses_popup_address_changed_after_lookup(editor, monkeypatch):
    selectors = {}
    frame = MagicMock()
    frame.locator.side_effect = lambda selector: selectors.setdefault(selector, MagicMock())
    monkeypatch.setattr(editor, '_select_text_occurrence', lambda *_: True)
    url = 'https://example.test/'
    frame.locator(editor.LINK_URL_INPUT_SELECTOR).input_value.side_effect = [url, 'https://unrelated.test/']

    assert editor._apply_link(frame, '공식 안내', 0, url) is None

    confirm = frame.locator(editor.LINK_CONFIRM_BUTTON_SELECTOR + ':visible:enabled')
    assert all(call.kwargs.get('trial') for call in confirm.click.call_args_list)


def test_link_can_be_removed_after_pre_submit_timeout_when_close_is_verified(editor, monkeypatch, capsys):
    selectors = {}
    frame = MagicMock()
    frame.locator.side_effect = lambda selector: selectors.setdefault(selector, MagicMock())
    monkeypatch.setattr(editor, '_select_text_occurrence', lambda *_: True)
    url_input = frame.locator(editor.LINK_URL_INPUT_SELECTOR)
    url_input.fill.side_effect = PlaywrightTimeoutError('URL field did not accept input')
    close_button = frame.locator(editor.LINK_POPUP_CLOSE_BUTTON_SELECTOR + ':visible')
    close_button.click.side_effect = PlaywrightTimeoutError('click response delayed')

    assert editor._apply_link(frame, '바로가기', 0, 'https://example.test/') is None
    close_button.click.assert_called_once()
    close_button.wait_for.assert_called_once_with(state='hidden', timeout=editor.POPUP_CHECK_TIMEOUT_MS)
    frame.locator(editor.LINK_CONFIRM_BUTTON_SELECTOR + ':visible:enabled').click.assert_not_called()
    log = capsys.readouterr().out
    assert '링크 삽입 요청 전 실패' in log
    assert '링크 팝업 닫힘 확인' in log


@pytest.mark.parametrize('cards', [
    [['https://unrelated.test/']],
    [['https://example.test/'], ['https://example.test/']],
    [[]],
])
def test_link_audit_rejects_wrong_duplicate_or_unreadable_card(editor, cards):
    frame = MagicMock()
    frame.locator.return_value.evaluate_all.return_value = cards

    urls = ['https://example.test/']
    with pytest.raises(editor.EditorError, match='임시저장을 중단'):
        editor.verify_link_cards(frame, urls, draft=True)
    page = MagicMock()
    page.frame_locator.return_value = frame
    with pytest.raises(editor.EditorError, match='발행을 중단'):
        editor.publish(page, None, inserted_urls=urls)
    frame.get_by_role.assert_not_called()


def test_draft_card_error_identifies_only_unmatched_sources(editor, capsys):
    frame = MagicMock()
    urls = ['https://example.test/PRIVATE?key=SECRET', 'https://example.test/ok']
    frame.locator.return_value.evaluate_all.return_value = [[urls[1]], ['https://example.test/OTHER']]
    with pytest.raises(editor.EditorError, match='예상=2개, 실제=2개'):
        editor.verify_link_cards(frame, urls, draft=True)
    log = capsys.readouterr().out
    assert '미확인 출처=2번(example.test' in log
    assert '예상 외 카드=2번(example.test' in log
    assert not any(value in log for value in ('PRIVATE', 'SECRET', 'OTHER', '1번'))
    frame.locator.return_value.evaluate_all.return_value = [[u] for u in urls]
    editor.verify_link_cards(frame, urls, draft=True)
    assert not capsys.readouterr().out


def test_editor_clipboard_isolation_and_error_cleanup(editor):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        if not Path(pw.chromium.executable_path).exists():
            pytest.skip('local Chromium unavailable')
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_content('<iframe></iframe>')
        frame = page.frame_locator('iframe')
        root = frame.locator('html')
        root.evaluate("""() => {
            window.copied = 'https://unrelated.test/product';
            Object.defineProperty(navigator, 'clipboard', {value: {
                readText: async () => window.copied, read: async () => [window.copied]
            }});
            window.allowed = () => [
                new Event('paste', {cancelable:true}),
                new Event('drop', {cancelable:true}),
                new InputEvent('beforeinput', {inputType:'insertFromPaste', cancelable:true}),
                ...['v','c'].map(key => new KeyboardEvent('keydown', {key,ctrlKey:true,cancelable:true}))
            ].map(e => document.body.dispatchEvent(e));
        }""")
        with pytest.raises(editor.EditorError, match='임시저장을 중단'):
            with editor.guard_editor_paste(frame):
                assert root.evaluate('() => allowed()') == [False, False, False, False, True]
                root.evaluate("() => window.copied = 'https://unrelated.test/new'")
                assert root.evaluate('() => navigator.clipboard.readText()') == ''
                assert root.evaluate('() => navigator.clipboard.read()') == []
                root.evaluate("""() => document.body.innerHTML =
                    '<div class="se-component se-oglink"><a href="https://unrelated.test/new">상품</a></div>'.repeat(2)""")
                editor.verify_link_cards(frame, [], draft=True)
        assert root.evaluate('() => allowed()') == [True] * 5
        assert root.evaluate('() => navigator.clipboard.readText()') == 'https://unrelated.test/new'
        assert root.evaluate('() => navigator.clipboard.read()') == ['https://unrelated.test/new']
        browser.close()


def test_upload_stalled_progress_and_previous_photo(editor, monkeypatch, tmp_path):
    from playwright.sync_api import sync_playwright
    from PIL import Image
    import image_uploader as uploader

    photo = tmp_path / 'test.png'
    Image.new('RGB', (10, 10), 'blue').save(photo)
    with sync_playwright() as pw:
        if not Path(pw.chromium.executable_path).exists():
            pytest.skip('local Chromium unavailable')
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_content('<iframe></iframe>')
        doc = page.frames[1]
        doc.set_content("""<button onclick="document.querySelector('input').click()">사진</button>
            <input type=file hidden><div class=se-image><img></div>
            <div id=progress hidden>업로드 준비 중입니다.</div>
            <script>
            const src = 'data:image/svg+xml,'+encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>');
            document.querySelector('img').src = src;
            document.querySelector('input').onchange = e => {
              e.target.value = '';
              if (!window.mode) return;
              document.querySelector('.se-image').append(document.querySelector('img').cloneNode());
              document.querySelector('#progress').hidden = window.mode !== 'busy';
            };
            </script>""")
        frame = page.frame_locator('iframe')
        monkeypatch.setattr(uploader, 'DEFAULT_TIMEOUT_MS', 1200)
        monkeypatch.setattr(uploader, 'UPLOAD_SAFETY_DELAY_MS', 100)
        with pytest.raises(editor.ImageUploadTimeout):
            with editor._body_step('이미지 업로드', timeout_error=editor.ImageUploadTimeout):
                uploader.upload_image(frame, str(photo))
        doc.evaluate("window.mode = 'busy'")
        with pytest.raises(PlaywrightTimeoutError, match='진행 표시=True'):
            uploader.upload_image(frame, str(photo))
        doc.evaluate("window.mode = 'ok'")
        uploader.upload_image(frame, str(photo))
        # Current editor exposes a separate insert menu and an aria-hidden toolbar label.
        doc.evaluate("""() => {
            document.querySelector('button').outerHTML = `
                <button data-group="insertMenu" data-name="image">사진</button>
                <button data-group="documentToolbar" data-name="image"
                        onclick="document.querySelector('input').click()">
                    <span aria-hidden="true">사진</span><span>사진 추가</span>
                </button>`;
        }""")
        before = frame.locator(uploader.IMAGE_SELECTOR).count()
        uploader.upload_image(frame, str(photo))
        assert frame.locator(uploader.IMAGE_SELECTOR).count() == before + 1
        browser.close()
