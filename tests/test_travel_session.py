from contextlib import contextmanager
from dataclasses import replace
from decimal import Decimal
from threading import Event
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest

from shopping_connect import AuthenticationRequired, Cancelled, ExtractionError, NetworkError, ShoppingSettings
from source.core import travel_session as travel


PRODUCT = {
    'productId': 'osaka-package', 'connectServiceType': 'TRAVEL_PACKAGE', 'name': '오사카 패키지',
    'url': 'https://pkgtour.naver.com/products/osaka', 'storeName': '여행사', 'salePrice': 500000,
    'discountedSalePrice': 450000, 'affiliateEnabled': True, 'shortenUrl': None,
    'extra': {'type': 'package', 'productType': 'overseas', 'tourTicket': False},
}
ACCOUNT = {'creator': True, 'activeSpaceIds': [123]}
SHORT_URL = 'https://naver.me/example'


@pytest.fixture
def linked_service(monkeypatch, tmp_path):
    service = travel.TravelService(ShoppingSettings())
    request = Mock()

    @contextmanager
    def client(cancel_event):
        yield request

    monkeypatch.setattr(service, '_client', client)
    monkeypatch.setattr(travel, '_marker_directory', lambda: tmp_path / 'pending-links')
    return service, request


def test_search_keeps_service_rank_and_only_qualifies_comparable_prices(linked_service):
    service, request = linked_service
    request.side_effect = [ACCOUNT, {'data': [
        {**PRODUCT, 'productId': 'ticket', 'extra': {'tourTicket': True}},
        PRODUCT,
        {**PRODUCT, 'productId': 'other', 'discountedSalePrice': None, 'extra': {}},
        PRODUCT,
    ], 'paging': {'total': 123, 'nextCursor': 'more'}}]
    results = service.search(' 오사카 ')
    assert [result.key for result in results] == ['ticket', 'osaka-package', 'other']
    assert [result.rank for result in results] == [1, 2, 3]
    ticket, package, other = results
    assert ticket.comparable_price is None
    assert package.seller == '여행사'
    assert package.display_price == '450,000원'
    assert package.comparable_price == Decimal('450000')
    assert package.price_basis == 'KRW:listing:package:overseas'
    assert other.display_price == '500,000원'
    assert other.comparable_price is None
    method, path = request.call_args.args
    assert method == 'GET'
    assert request.call_count == 2
    assert urlsplit(path).path == travel.PRODUCTS
    assert parse_qs(urlsplit(path).query) == {'serviceType': ['TRAVEL_PACKAGE'], 'query': ['오사카']}


def test_reuses_existing_link_after_product_and_scope_validation(linked_service):
    service, request = linked_service
    request.side_effect = [ACCOUNT, {**PRODUCT, 'shortenUrl': SHORT_URL}]
    link = service.resolve_affiliate_link(service._offer(PRODUCT, '123', 1))
    assert link == travel.TravelLink(SHORT_URL, reused=True)
    assert [call.args[0] for call in request.call_args_list] == ['GET', 'GET']
    detail_path = request.call_args.args[1]
    assert urlsplit(detail_path).path == travel.PRODUCT_DETAIL
    assert parse_qs(urlsplit(detail_path).query) == {'productUrl': [PRODUCT['url']]}


def test_does_not_issue_if_connected_space_changes(linked_service):
    service, request = linked_service
    request.return_value = {'creator': True, 'activeSpaceIds': [456]}
    with pytest.raises(AuthenticationRequired):
        service.resolve_affiliate_link(service._offer(PRODUCT, '123', 1))
    request.assert_called_once_with('GET', travel.CURRENT_ACCOUNT)


@pytest.mark.parametrize('detail', [
    {key: value for key, value in PRODUCT.items() if key != 'shortenUrl'},
    {**PRODUCT, 'shortenUrl': 'https://naver.me.invalid/example'},
    {**PRODUCT, 'productId': 'different'},
])
def test_unverified_detail_disallows_a_new_link(linked_service, detail):
    service, request = linked_service
    request.side_effect = [ACCOUNT, detail]
    with pytest.raises(ExtractionError):
        service.resolve_affiliate_link(service._offer(PRODUCT, '123', 1))
    assert request.call_count == 2


def test_writes_once_and_verifies_the_link_reappeared(linked_service):
    service, request = linked_service
    request.side_effect = [ACCOUNT, PRODUCT, PRODUCT, {'connectUrlId': 42, 'url': SHORT_URL},
                           {**PRODUCT, 'shortenUrl': SHORT_URL}]
    result = service.resolve_affiliate_link(service._offer(PRODUCT, '123', 1))
    assert result == travel.TravelLink(SHORT_URL, reused=False)
    _, detail, locked_detail, issue, reread = request.call_args_list
    assert issue.args == ('POST', travel.ISSUE_LINK)
    assert issue.kwargs == {'space': '123', 'data': {'url': PRODUCT['url']}}
    assert locked_detail == reread == detail


def test_unknown_result_blocks_duplicate_post_across_operations(linked_service):
    service, request = linked_service
    offer = service._offer(PRODUCT, '123', 1)
    request.side_effect = [ACCOUNT, PRODUCT, PRODUCT, NetworkError('timeout'), ACCOUNT, PRODUCT,
                           ACCOUNT, {**PRODUCT, 'shortenUrl': SHORT_URL}]
    with pytest.raises(travel.TravelError, match='결과를 확인하지 못했습니다'):
        service.resolve_affiliate_link(offer)
    with pytest.raises(travel.TravelError, match='이전 여행 링크'):
        service.resolve_affiliate_link(offer)
    result = service.resolve_affiliate_link(offer)
    assert result == travel.TravelLink(SHORT_URL, reused=True)
    assert sum(call.args[0] == 'POST' for call in request.call_args_list) == 1


def test_invalid_product_and_cancellation_do_not_send_requests(linked_service):
    service, request = linked_service
    invalid = replace(service._offer(PRODUCT, '123', 1), detail_url='https://pkgtour.naver.com.invalid/products/osaka')
    with pytest.raises(travel.TravelError):
        service.resolve_affiliate_link(invalid)
    event = Event()
    event.set()
    with pytest.raises(Cancelled):
        service.search('오사카', cancel_event=event)
    request.assert_not_called()


def test_default_browser_opens_only_the_verified_public_route(linked_service, monkeypatch):
    service, _ = linked_service
    monkeypatch.setattr(service, '_open_in_shared_chrome', Mock(return_value=False))
    browser = Mock(return_value=True)
    monkeypatch.setattr(travel.webbrowser, 'open_new_tab', browser)
    service.open_official_site()
    browser.assert_called_once_with('https://brandconnect.naver.com/redirect/travel-connect/products')
