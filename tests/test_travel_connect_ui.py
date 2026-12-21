from decimal import Decimal
from threading import Event
from unittest.mock import Mock

import pytest

from source.core import shopping_session, travel_session
from source.ui import shopping_ui


@pytest.fixture
def connect_pages(qtbot, monkeypatch):
    settings = shopping_session.ShoppingSettings()
    monkeypatch.setattr(shopping_session, 'load_settings', lambda: settings)

    def populate_accounts(combo, current, enabled=False):
        combo.addItem('기본', None)
        combo.addItem('테스트 계정', 'test-account')

    enqueue = Mock()
    pages = shopping_ui.ShoppingPages(enqueue, populate_accounts, Mock(), Mock())
    qtbot.addWidget(pages.page)
    qtbot.addWidget(pages.settings_page)
    return pages, enqueue


def offer(key, price=None, basis=''):
    return travel_session.TravelOffer(
        key=key, scope='fixture', title=key, seller='테스트 판매처',
        display_price=f'{price} 표시' if price is not None else None,
        detail_url=f'https://seller.example/{key}', rank=0,
        comparable_price=Decimal(price) if price is not None else None,
        price_basis=basis,
    )


def result_titles(pages):
    return [pages.travel_results.item(row).text().splitlines()[0]
            for row in range(pages.travel_results.count())]


def test_left_navigation_opens_connect_page_on_shopping_tab(qtbot, monkeypatch, tmp_path):
    from source.ui import app
    from source.style_multitask import storage

    for name in ('QUEUE_STATE_JSON_PATH', 'TASKS_JSON_PATH', 'INPUT_DEFAULTS_JSON_PATH',
                 'ACCOUNT_PROFILES_JSON_PATH', 'LAST_ACCOUNT_JSON_PATH', 'POST_RESULT_ROOT',
                 'AGENTS_DIR'):
        monkeypatch.setattr(app.config, name, tmp_path / name)
    agents_path = tmp_path / 'AGENTS.md'
    agents_path.write_text('# 테스트 지침', encoding='utf-8')
    monkeypatch.setattr(app.config, 'AGENTS_MD_PATH', agents_path)
    image_prompts = tmp_path / 'image_prompts'
    image_prompts.mkdir()
    (image_prompts / 'image_agent_real.md').write_text('참고 사진으로 생성', encoding='utf-8')
    monkeypatch.setattr(app.config, 'IMAGE_PROMPTS_DIR', image_prompts)
    monkeypatch.setattr(storage, 'STYLE_TASKS_PATH', tmp_path / 'style_tasks.json')
    monkeypatch.setattr(shopping_session, 'load_settings', shopping_session.ShoppingSettings)
    window = app.MainWindow()
    qtbot.addWidget(window)

    parent = window.navigation.topLevelItem(1)
    connect_item = parent.child(0)
    assert connect_item.text(0) == '네이버 커넥트'
    window.navigation.setCurrentItem(connect_item)
    assert window.pages.currentWidget() is window.shopping_pages.page
    tabs = window.shopping_pages.connect_tabs
    assert [tabs.tabText(index) for index in range(tabs.count())] == ['쇼핑 커넥트', '여행 커넥트']
    assert tabs.currentIndex() == 0

    shopping_prompt = window.shopping_pages.image_prompt_combo
    input_prompt = window.input_tab.image_prompt_combo
    prompt_name = 'image_agent_real.md'
    shopping_prompt.setCurrentIndex(shopping_prompt.findData(prompt_name))
    assert input_prompt.currentData() == prompt_name
    assert app.pipeline.load_input_defaults().image_prompt_name == prompt_name

    reopened = app.MainWindow()
    qtbot.addWidget(reopened)
    assert reopened.input_tab.image_prompt_combo.currentData() == prompt_name
    assert reopened.shopping_pages.image_prompt_combo.currentData() == prompt_name

    input_prompt.setCurrentIndex(0)
    assert shopping_prompt.currentData() is None
    assert app.pipeline.load_input_defaults().image_prompt_name is None


def test_popular_city_searches_once_and_sorts_only_comparable_prices(connect_pages, qtbot, monkeypatch):
    pages, _ = connect_pages
    per_person, per_group = 'KRW/person', 'KRW/group'
    offers = [offer('person-high', 60, per_person), offer('group-high', 20, per_group),
              offer('unknown'), offer('first-tie', 30, per_person),
              offer('group-low', 10, per_group), offer('second-tie', 30, per_person),
              offer('different-currency', 1, 'JPY/person')]
    service = Mock()
    service.search.return_value = offers
    monkeypatch.setattr(travel_session, 'TravelService', Mock(return_value=service))
    open_url = Mock()
    monkeypatch.setattr(shopping_ui.QDesktopServices, 'openUrl', open_url)

    pages.connect_tabs.setCurrentIndex(1)
    pages.travel_region_combo.setCurrentText('일본')
    assert service.search.call_count == 0
    pages.travel_favorite_buttons[1].click()
    qtbot.waitUntil(lambda: pages.travel_search_button.isEnabled())

    service.search.assert_called_once_with('도쿄', cancel_event=pages.worker.cancel_event)
    assert pages.travel_keyword_edit.text() == '도쿄'
    assert pages.travel_sort_combo.currentData() == 'original'
    assert result_titles(pages) == [item.title for item in offers]
    assert '판매처: 테스트 판매처 · 가격: 60 표시' in pages.travel_results.item(0).text()
    pages.travel_results.setCurrentRow(0)
    pages.travel_detail_button.click()
    assert open_url.call_args.args[0].toString() == offers[0].detail_url

    assert pages.travel_sort_combo.model().item(1).isEnabled()
    pages.travel_sort_combo.setCurrentIndex(1)
    assert result_titles(pages) == ['first-tie', 'group-low', 'unknown', 'second-tie',
                                   'group-high', 'person-high', 'different-currency']
    pages.travel_sort_combo.setCurrentIndex(0)
    assert result_titles(pages) == [item.title for item in offers]


@pytest.mark.parametrize('invalidate', ['cancel', 'account_change'])
def test_late_travel_search_cannot_repopulate_results(connect_pages, qtbot, monkeypatch, invalidate):
    pages, _ = connect_pages
    started, release = Event(), Event()

    def search(keyword, *, cancel_event=None):
        started.set()
        if not release.wait(timeout=5):
            raise RuntimeError('test did not release the search response')
        return [offer('late-result')]

    monkeypatch.setattr(travel_session, 'TravelService', Mock(return_value=Mock(search=search)))
    pages.connect_tabs.setCurrentIndex(1)
    pages.travel_keyword_edit.setText('오사카 가이드투어')
    pages.travel_keyword_edit.returnPressed.emit()
    worker = pages.worker
    try:
        qtbot.waitUntil(started.is_set)
        if invalidate == 'cancel':
            pages.travel_cancel_button.click()
        else:
            pages.account_combo.setCurrentIndex(1)
        assert worker.cancel_event.is_set()
    finally:
        release.set()
        qtbot.waitUntil(lambda: pages.travel_search_button.isEnabled())

    assert pages.travel_results.count() == 0
    assert not pages.travel_sort_combo.model().item(1).isEnabled()
    assert '검색 결과 1개' not in pages.travel_status.text()
    if invalidate == 'account_change':
        assert '계정이 변경' in pages.travel_status.text()


@pytest.mark.parametrize('reused', [True, False])
def test_shopping_defaults_and_mixed_form_keep_explicit_link_types(connect_pages, qtbot, monkeypatch, reused):
    pages, enqueue = connect_pages
    shopping_url = 'https://naver.me/shopping-test'
    travel_url = 'https://naver.me/travel-test'
    manual_url = 'https://naver.me/manual-test'
    generic_url = 'https://naver.me/unclassified-test'
    product = shopping_session.Product('1', '테스트 상품')
    shop = Mock()
    shop.search.return_value = shopping_session.SearchResult([product], total=1, collected=1)
    shop.issue_link.return_value = shopping_url
    monkeypatch.setattr(shopping_session, 'ShoppingService', Mock(return_value=shop))
    tour = offer('tour')
    travel = Mock()
    travel.search.return_value = [tour]
    travel.resolve_affiliate_link.return_value = travel_session.TravelLink(travel_url, reused=reused)
    monkeypatch.setattr(travel_session, 'TravelService', Mock(return_value=travel))
    monkeypatch.setattr(shopping_ui.QInputDialog, 'getText', lambda *_args: (manual_url, True))

    assert pages.connect_tabs.tabText(pages.connect_tabs.currentIndex()) == '쇼핑 커넥트'
    pages.keyword_edit.setText('테스트 상품')
    pages.search_button.click()
    qtbot.waitUntil(lambda: pages.search_button.isEnabled())
    shop.search.assert_called_once_with('테스트 상품', sort='relevance', max_items=300,
                                        cancel_event=pages.worker.cancel_event)
    assert pages.results.count() == 1
    pages.results.setCurrentRow(0)
    pages.add_button.click()
    qtbot.waitUntil(lambda: pages.add_button.isEnabled())
    shop.issue_link.assert_called_once_with(product, cancel_event=pages.worker.cancel_event)
    assert pages.links_edit.toPlainText() == shopping_url

    pages.connect_tabs.setCurrentIndex(1)
    pages.title_edit.setText('테스트 초안')
    pages.memo_edit.setPlainText('이전 상품 메모')
    pages.travel_keyword_edit.setText('가이드투어')
    pages.travel_search_button.click()
    qtbot.waitUntil(lambda: pages.travel_search_button.isEnabled())
    pages.travel_results.setCurrentRow(0)
    pages.travel_add_button.click()
    qtbot.waitUntil(lambda: pages.travel_add_button.isEnabled())
    travel.resolve_affiliate_link.assert_called_once_with(tour, cancel_event=pages.worker.cancel_event)
    assert ('재사용' if reused else '발급해 추가') in pages.travel_status.text()
    assert pages.links_edit.toPlainText() == travel_url
    assert pages.memo_edit.toPlainText() == ''

    pages.travel_paste_button.click()
    pages.links_edit.append(generic_url)
    pages.submit_button.click()
    context, title = enqueue.call_args.args
    assert title == '테스트 초안'
    assert generic_url in context.comment
    assert shopping_url not in context.comment
    assert '이전 상품 메모' not in context.comment
    assert context.connect_affiliate_links == {travel_url: 'travel', manual_url: 'travel'}

    pages.connect_tabs.setCurrentIndex(0)
    pages.memo_edit.setPlainText('여행 상품 메모')
    pages.add_button.click()
    qtbot.waitUntil(lambda: pages.add_button.isEnabled())
    assert pages.links_edit.toPlainText() == shopping_url
    assert pages.memo_edit.toPlainText() == ''
    pages.links_edit.setPlainText(f'{shopping_url}\n{manual_url}\n{generic_url}')
    pages.submit_button.click()
    context, title = enqueue.call_args.args
    assert title == '테스트 초안'
    assert context.connect_affiliate_links == {shopping_url: 'shopping'}

    pages.links_edit.setPlainText(f'{shopping_url}\n{generic_url}')
    pages.connect_tabs.setCurrentIndex(1)
    pages.travel_paste_button.click()
    pages.submit_button.click()
    context, _ = enqueue.call_args.args
    assert context.connect_affiliate_links == {shopping_url: 'shopping', manual_url: 'travel'}


def test_travel_failure_offers_official_site_and_manual_paste(connect_pages, qtbot, monkeypatch):
    pages, _ = connect_pages
    service = Mock()
    service.search.side_effect = shopping_session.AuthenticationRequired('네이버 연결 또는 여행 권한 필요')
    monkeypatch.setattr(travel_session, 'TravelService', Mock(return_value=service))
    pages.travel_keyword_edit.setText('여행 패키지')
    pages.travel_search_button.click()
    qtbot.waitUntil(lambda: pages.travel_search_button.isEnabled())
    assert '연결 또는 여행 권한 필요' in pages.travel_status.text()
    assert '공식 사이트에서 직접 발급해 붙여넣으세요' in pages.travel_status.text()

    pages.travel_official_button.click()
    qtbot.waitUntil(lambda: pages.travel_official_button.isEnabled())
    service.open_official_site.assert_called_once_with(cancel_event=pages.worker.cancel_event)
    assert '복사해 붙여넣으세요' in pages.travel_status.text()

    monkeypatch.setattr(shopping_ui.QInputDialog, 'getText', lambda *_args: ('https://example.com/invalid', True))
    pages.travel_paste_button.click()
    assert not pages.links_edit.toPlainText()
    assert 'https://naver.me/' in pages.travel_status.text()

    service.search.side_effect = None
    service.search.return_value = [offer('tour')]
    service.resolve_affiliate_link.return_value = travel_session.TravelLink('https://example.com/invalid', reused=False)
    pages.links_edit.setPlainText('https://naver.me/previous')
    pages.memo_edit.setPlainText('이전 상품 메모')
    pages.travel_search_button.click()
    qtbot.waitUntil(lambda: pages.travel_search_button.isEnabled())
    pages.travel_results.setCurrentRow(0)
    pages.travel_add_button.click()
    qtbot.waitUntil(lambda: pages.travel_add_button.isEnabled())
    assert '발급된 링크의 형식을 확인할 수 없습니다' in pages.travel_status.text()
    assert pages.links_edit.toPlainText() == 'https://naver.me/previous'
    assert pages.memo_edit.toPlainText() == '이전 상품 메모'
