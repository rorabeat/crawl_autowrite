from contextlib import contextmanager
from unittest.mock import MagicMock
import threading
import pytest
from source.core import shopping_session as sc

@pytest.fixture
def service(monkeypatch):
    svc = sc.ShoppingService(sc.ShoppingSettings())
    ctx = MagicMock()
    @contextmanager
    def session():
        yield ctx
    monkeypatch.setattr(svc, '_session', session)
    return svc, ctx

def response(ctx, payload, status=200):
    r = MagicMock(status=status, ok=200 <= status < 300)
    r.json.return_value = payload
    ctx.request.fetch.return_value = r
    return r

ME = {'creator': True, 'activeSpaceIds': [123]}
ITEM = {'id': 10, 'enabled': True, 'productStatus': 'SALE', 'productName': '상품',
        'discountedSalePrice': 9000, 'commissionRate': 3, 'promotionCommissionRate': 2,
        'shortenUrl': None}

def test_connection_discovers_identity_without_closing_browser(service):
    svc, ctx = service
    r = response(ctx, ME)
    assert svc.connect().account_root.endswith('/123')
    args, kw = ctx.request.fetch.call_args
    assert args[0] == svc.GATEWAY + '/brand-connect/query/me'
    assert kw['max_redirects'] == 0 and 'cookie' not in kw['headers']
    ctx.close.assert_not_called()
    r.dispose.assert_called_once()

@pytest.mark.parametrize('status, exception', [(401, sc.AuthenticationRequired), (403, sc.AuthenticationRequired), (302, sc.NetworkError), (500, sc.NetworkError)])
def test_error_status_does_not_leak_response(service, status, exception):
    svc, ctx = service
    r = response(ctx, {'secret': 'PRIVATE'}, status)
    with pytest.raises(exception) as error:
        svc.connect()
    assert 'PRIVATE' not in str(error.value)
    r.dispose.assert_called_once()

def test_account_switch_is_detected_before_link_request(service, monkeypatch):
    svc, ctx = service
    response(ctx, {'creator': True, 'activeSpaceIds': [456]})
    product = sc.Product('10', '상품', space_id='123')
    with pytest.raises(sc.AuthenticationRequired):
        svc.issue_link(product)
    assert ctx.request.fetch.call_count == 1

def test_search_pagination_and_mapping(service, monkeypatch):
    svc, ctx = service
    call = MagicMock(side_effect=[ME,
        {'data': [ITEM], 'paging': {'total': 2, 'nextCursor': 'next'}},
        {'data': [{**ITEM, 'id': 11, 'commissionRate': 10}], 'paging': {'total': 2}}])
    monkeypatch.setattr(svc, '_call', call)
    result = svc.search('상품', sort='commission')
    assert [p.id for p in result.products] == ['11', '10']
    assert result.products[1].commission == 5
    assert all(p.space_id == '123' for p in result.products)
    assert result.total == result.collected == 2
    assert 'cursor=next' in call.call_args.args[2]

def test_repeated_page_fails_instead_of_looping(service, monkeypatch):
    svc, _ = service
    page = {'data': [ITEM], 'paging': {'nextCursor': 'repeat'}}
    monkeypatch.setattr(svc, '_call', MagicMock(side_effect=[ME, page, page]))
    with pytest.raises(sc.ExtractionError):
        svc.search('상품')

def test_existing_link_reused_without_post(service, monkeypatch):
    svc, _ = service
    call = MagicMock(side_effect=[ME, {**ITEM, 'shortenUrl': 'https://naver.me/existing'}])
    monkeypatch.setattr(svc, '_call', call)
    assert svc.issue_link(sc.Product('10', '상품', space_id='123')) == 'https://naver.me/existing'
    assert all(c.args[1] == 'GET' for c in call.call_args_list)

def test_new_link_is_issued_once(service, monkeypatch):
    svc, _ = service
    call = MagicMock(side_effect=[ME, ITEM, {'url': 'https://naver.me/new'}])
    monkeypatch.setattr(svc, '_call', call)
    assert svc.issue_link(sc.Product('10', '상품', space_id='123')) == 'https://naver.me/new'
    assert [c.args[1] for c in call.call_args_list] == ['GET', 'GET', 'POST']

def test_unknown_issue_result_is_not_retried(service, monkeypatch):
    svc, _ = service
    call = MagicMock(side_effect=[ME, ITEM, sc.NetworkError('timeout')])
    monkeypatch.setattr(svc, '_call', call)
    with pytest.raises(sc.ShoppingError, match='발급 결과'):
        svc.issue_link(sc.Product('10', '상품', space_id='123'))
    assert call.call_count == 3

def test_cancel_before_request(service):
    svc, ctx = service
    event = threading.Event(); event.set()
    with pytest.raises(sc.Cancelled): svc.search('상품', cancel_event=event)
    ctx.request.fetch.assert_not_called()

def test_shared_session_uses_publisher_profile(monkeypatch):
    import config
    from source.NaverAutoWrite.login_session import session
    import playwright.sync_api
    ctx = MagicMock(); pw = MagicMock()
    @contextmanager
    def shared(playwright, profile):
        assert playwright is pw and profile == config.publish_profile()
        yield ctx
    starter = MagicMock(); starter.return_value.__enter__.return_value = pw
    monkeypatch.setattr(playwright.sync_api, 'sync_playwright', starter)
    monkeypatch.setattr(session, 'chrome_endpoint', lambda profile: None)
    monkeypatch.setattr(session, 'chrome_session', shared)
    with sc.ShoppingService(sc.ShoppingSettings())._session() as actual:
        assert actual is ctx
    ctx.close.assert_not_called()
    pw.chromium.launch_persistent_context.assert_not_called()


def test_running_publisher_chrome_allows_parallel_shopping_request(monkeypatch):
    import config
    import playwright.sync_api
    from source.NaverAutoWrite.login_session import session

    ctx = MagicMock()
    browser = MagicMock(contexts=[ctx])
    pw = MagicMock()
    pw.chromium.connect_over_cdp.return_value = browser
    starter = MagicMock()
    starter.return_value.__enter__.return_value = pw
    monkeypatch.setattr(playwright.sync_api, 'sync_playwright', starter)
    monkeypatch.setattr(session, 'chrome_endpoint', lambda profile: 'ws://127.0.0.1:1234/devtools/browser/test')
    fallback = MagicMock()
    monkeypatch.setattr(session, 'chrome_session', fallback)

    with sc.ShoppingService(sc.ShoppingSettings())._session() as actual:
        assert actual is ctx
    pw.chromium.connect_over_cdp.assert_called_once()
    fallback.assert_not_called()
    ctx.close.assert_not_called()

def test_settings_ui_has_no_separate_login_or_profile(qtbot, monkeypatch):
    from source.ui import shopping_ui as ui
    monkeypatch.setattr(sc, 'load_settings', lambda: sc.ShoppingSettings())
    def populate(combo, current, enabled=False):
        combo.addItem('기본', None)
    pages = ui.ShoppingPages(lambda *args: None, populate, lambda *args: None, lambda combo, current: None)
    qtbot.addWidget(pages.page); qtbot.addWidget(pages.settings_page)
    assert not hasattr(pages, 'root_edit') and not hasattr(pages, 'profile_edit')
    assert pages.login_button.text() == '쇼핑 커넥트 연결 확인'
    assert '네이버' in pages.shopping_status.text()
    pages.settings.account_root = 'https://brandconnect.naver.com/123'
    pages._invalidate_shopping()
    assert pages.settings.account_root == ''
