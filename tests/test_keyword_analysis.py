import json
import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timedelta
from datetime import timezone
from unittest.mock import Mock

from NaverBlogCrawlingByPlayWright import blogcontentsClawring as crawler
from source.keyword import analysis, clients
from source.keyword.storage import KeywordStorage


def test_blog_search_uses_hub_in_keyword_analysis_and_crawler(monkeypatch):
    request = Mock()
    request.return_value.status_code = 200
    request.return_value.json.return_value = {
        'items': [{'link': 'https://blog.naver.com/example/1'}], 'total': 1,
    }
    monkeypatch.setattr(clients.requests, 'get', request)
    monkeypatch.setenv('NAVER_API_HUB_CLIENT_ID', 'hub-id')
    monkeypatch.setenv('NAVER_API_HUB_CLIENT_SECRET', 'hub-secret')
    result = clients.search_blog(
        '수원', {'client_id': 'hub-id', 'client_secret': 'hub-secret'},
        threading.Event(), start=2, display=1,
    )
    assert result['total'] == 1
    clients.search_blog('수원', {'client_id': 'hub-id', 'client_secret': 'hub-secret'},
                        threading.Event(), display=10, sort='sim')
    assert crawler.get_blog_posts_by_keyword('수원', 1) == ['https://blog.naver.com/example/1']

    assert request.call_count == 3
    for call, sort, start, display in zip(request.call_args_list, ('date', 'sim', 'sim'), (2, 1, 1), (1, 10, 1)):
        assert call.args == ('https://naverapihub.apigw.ntruss.com/search/v1/blog',)
        assert call.kwargs['headers'] == {
            'X-NCP-APIGW-API-KEY-ID': 'hub-id',
            'X-NCP-APIGW-API-KEY': 'hub-secret',
        }
        assert call.kwargs['params'] == {'query': '수원', 'sort': sort, 'start': start, 'display': display}
        assert call.kwargs['allow_redirects'] is False


def test_dates_duplicates_and_unknown_volume(monkeypatch, tmp_path):
    today = datetime.now(timezone(timedelta(hours=9))).date()
    monkeypatch.setattr(analysis, 'related_keywords', lambda *args: {'keywordList': [{'relKeyword': '테스트', 'monthlyPcQcCnt': '< 10', 'monthlyMobileQcCnt': 100}]})
    items = [{'link': str(i), 'postdate': (today - timedelta(days=i)).strftime('%Y%m%d'), 'title': '테스트'}
             for i in (0, 6, 7, 29, 30)]
    items.append(items[0])
    monkeypatch.setattr(analysis, 'search_blog', lambda *args, **kwargs: {'items': items, 'total': len(items)})
    result = analysis.analyze('테스트', {}, {}, threading.Event())[0]
    assert (result.count_7, result.count_30) == (2, 4)
    assert result.exact_7 and result.exact_30 and result.competition is None
    store = KeywordStorage(tmp_path / 'keywords.db')
    store.save([result])
    assert store.list()[0] == result
    store.delete([result.key])
    assert store.list() == []


def test_search_volume_distinguishes_unmatched_candidates_from_missing_counts(monkeypatch, tmp_path):
    monkeypatch.setattr(analysis, 'related_keywords', lambda *args: {'keywordList': [
        {'relKeyword': '낮은검색량', 'monthlyPcQcCnt': '<10', 'monthlyMobileQcCnt': 120},
        {'relKeyword': '값누락'},
    ]})
    monkeypatch.setattr(analysis, 'search_blog', lambda *args, **kwargs: {'items': [], 'total': 0})
    results = analysis.analyze('대표어', {}, {}, threading.Event(),
                               candidates=['낮은 검색량', '값 누락', '일치 없음'], maximum_volume=125)
    assert [row.search_keyword_matched for row in results] == [True, True, False]
    assert [row.monthly_bounds for row in results] == [(120, 129), (0, None), (0, None)]
    store = KeywordStorage(tmp_path / 'keywords.db')
    store.save(results)
    assert store.list() == sorted(results, key=lambda row: row.key)


def test_first_page_only_even_when_api_total_exceeds_1000(monkeypatch):
    today = datetime.now(timezone(timedelta(hours=9))).strftime('%Y%m%d')
    monkeypatch.setattr(analysis, 'related_keywords', lambda *args: {'keywordList': []})
    search = Mock(return_value={'items': [
        {'link': str(i), 'postdate': today, 'title': 'word' if i < 12 or i == 100 else 'other'}
        for i in range(101)
    ], 'total': 2000})
    monkeypatch.setattr(analysis, 'search_blog', search)
    cancel = threading.Event()
    result, = analysis.analyze('word', {}, {}, cancel)
    search.assert_called_once_with('word', {}, cancel, start=1, display=100, sort='date')
    assert result.count_30 == 100 and not result.exact_30 and not result.exact_7
    assert result.title_count_30 == result.competition_publications == 12
    assert result.blog_sample_limit == 100 and result.status == 'complete'


def test_auth_and_cancelled_retry(monkeypatch):
    from source.keyword import clients
    import pytest
    class Response:
        status_code = 401
        headers = {}
    monkeypatch.setattr(clients.requests, 'get', lambda *a, **k: Response())
    with pytest.raises(clients.ApiError, match='authentication'):
        clients.search_blog('word', {'client_id': 'x', 'client_secret': 'y'}, threading.Event())
    Response.status_code = 429
    class CancelOnWait:
        def is_set(self): return False
        def wait(self, delay): return True
    with pytest.raises(clients.ApiError, match='cancelled'):
        clients.search_blog('word', {'client_id': 'x', 'client_secret': 'y'}, CancelOnWait())


def test_network_and_redirect(monkeypatch):
    from source.keyword import clients
    import pytest
    def fail(*args, **kwargs):
        raise clients.requests.Timeout()
    monkeypatch.setattr(clients.requests, 'get', fail)
    with pytest.raises(clients.ApiError, match='network'):
        clients.search_blog('word', {'client_id': 'x', 'client_secret': 'y'}, threading.Event())
    class Redirect:
        status_code = 302
        headers = {}
    def redirect(*args, **kwargs):
        assert kwargs['allow_redirects'] is False
        return Redirect()
    monkeypatch.setattr(clients.requests, 'get', redirect)
    with pytest.raises(clients.ApiError, match='request'):
        clients.search_blog('word', {'client_id': 'x', 'client_secret': 'y'}, threading.Event())


def test_seed_matching_and_storage_protection(monkeypatch, tmp_path):
    monkeypatch.setattr(analysis, 'related_keywords', lambda *args: {'keywordList': [
        {'relKeyword': '블로그키워드', 'monthlyPcQcCnt': 10, 'monthlyMobileQcCnt': 20},
        {'relKeyword': '블로그키워드', 'monthlyPcQcCnt': 99, 'monthlyMobileQcCnt': 99}]})
    monkeypatch.setattr(analysis, 'search_blog', lambda *args, **kwargs: {'items': [], 'total': 0})
    results = analysis.analyze('블로그 키워드', {}, {}, threading.Event())
    assert len(results) == 1 and results[0].keyword == '블로그 키워드'
    assert (results[0].pc, results[0].mobile) == (10, 20)
    store = KeywordStorage(tmp_path / 'keywords.db')
    assert store.save(results) == {results[0].key}
    results[0].status = 'incomplete'
    assert store.save(results) == set()
    assert store.list()[0].status == 'complete'


def test_missing_total_is_failed(monkeypatch):
    monkeypatch.setattr(analysis, 'related_keywords', lambda *args: {'keywordList': []})
    monkeypatch.setattr(analysis, 'search_blog', lambda *args, **kwargs: {'items': []})
    assert analysis.analyze('word', {}, {}, threading.Event())[0].status == 'error'


def test_responded_items_cannot_exceed_total(monkeypatch):
    today = datetime.now(timezone(timedelta(hours=9))).strftime('%Y%m%d')
    monkeypatch.setattr(analysis, 'related_keywords', lambda *args: {'keywordList': []})
    monkeypatch.setattr(analysis, 'search_blog', lambda *args, **kwargs: {
        'items': [{'postdate': today, 'title': 'word'}], 'total': 0,
    })
    result, = analysis.analyze('word', {}, {}, threading.Event())
    assert result.status == 'error'
    assert result.competition_publications is None


def test_independent_exactness_and_bad_records(monkeypatch):
    today = datetime.now(timezone(timedelta(hours=9))).date()
    monkeypatch.setattr(analysis, 'related_keywords', lambda *args: {'keywordList': []})
    def page(*args, **kwargs):
        start = kwargs['start']
        return {'items': [{'link': str(start + i), 'postdate': (today - timedelta(days=7)).strftime('%Y%m%d')} for i in range(100)], 'total': 2000}
    monkeypatch.setattr(analysis, 'search_blog', page)
    result = analysis.analyze('word', {}, {}, threading.Event())[0]
    assert result.exact_7 and not result.exact_30
    monkeypatch.setattr(analysis, 'search_blog', lambda *a, **k: {'items': [{'link': 'a', 'postdate': 'bad'}, {'postdate': '20250101'}], 'total': 2})
    result = analysis.analyze('word', {}, {}, threading.Event())[0]
    assert not result.exact_7 and result.error == 'invalid_data'


def test_zero_search_volume_and_100_item_page(monkeypatch):
    today = datetime.now(timezone(timedelta(hours=9))).strftime('%Y%m%d')
    monkeypatch.setattr(analysis, 'related_keywords', lambda *args: {'keywordList': [{'relKeyword': 'word', 'monthlyPcQcCnt': 0, 'monthlyMobileQcCnt': 0}]})
    calls = []
    def page(*args, **kwargs):
        start = kwargs['start']
        calls.append(start)
        count = 100 if start == 1 else 1
        return {'items': [{'link': str(start + i), 'postdate': today, 'title': 'word'} for i in range(count)], 'total': 101}
    monkeypatch.setattr(analysis, 'search_blog', page)
    result = analysis.analyze('word', {}, {}, threading.Event())[0]
    assert calls == [1] and result.count_30 == 100 and not result.exact_30
    assert result.competition_publications == 100
    assert result.competition is None


def test_malformed_api_rows_do_not_create_exact_counts(monkeypatch):
    today = datetime.now(timezone(timedelta(hours=9))).strftime('%Y%m%d')
    monkeypatch.setattr(analysis, 'related_keywords', lambda *args: {'keywordList': [
        {'relKeyword': None},
        {'relKeyword': 'word', 'monthlyPcQcCnt': -1, 'monthlyMobileQcCnt': True},
    ]})
    monkeypatch.setattr(analysis, 'search_blog', lambda *args, **kwargs: {
        'items': [{'link': 'bad-date', 'postdate': 'invalid'},
                  {'link': 'valid', 'postdate': today, 'title': 'word'}],
        'total': 2,
    })
    result, = analysis.analyze('word', {}, {}, threading.Event())
    assert (result.pc, result.mobile) == (None, None)
    assert result.count_30 == 1 and not result.exact_30
    assert result.status == 'incomplete'


def test_missing_ad_result_is_an_api_error(monkeypatch):
    import pytest

    monkeypatch.setattr(analysis, 'related_keywords', lambda *args: {})
    with pytest.raises(analysis.ApiError, match='response'):
        analysis.analyze('word', {}, {}, threading.Event())


def test_title_counts_use_all_tokens_and_calendar_boundaries_without_requiring_links(monkeypatch, tmp_path):
    today = datetime.now(timezone(timedelta(hours=9))).date()
    monkeypatch.setattr(analysis, 'related_keywords', lambda *args: {'keywordList': []})
    items = [
        ('a', 0, '<b>DIY</b> 오르골'),
        ('a', 0, '<B>오르골</B> DIY'),
        ('b', 6, '오르<b>골</b>&nbsp;d&#105;y'),
        ('c', 7, '오르골 만들기'),
        ('d', 29, None),
        (None, 29, '<em>diy</em> 오르골 체험'),
        ('attribute', 29, '<span title="DIY">오르골</span>'),
        ('e', 30, '기간 경계를 확인할 글'),
        ('f', -1, '오르골 DIY'),
    ]
    search = Mock(return_value={'items': [
        {'link': link, 'postdate': (today - timedelta(days=age)).strftime('%Y%m%d'), 'title': title}
        for link, age, title in items
    ], 'total': 2000})
    monkeypatch.setattr(analysis, 'search_blog', search)

    result, = analysis.analyze('오르골 DIY', {}, {}, threading.Event())

    search.assert_called_once()
    assert (result.title_count_7, result.title_count_30) == (3, 4)
    assert result.title_exact_7 and result.title_exact_30
    store = KeywordStorage(tmp_path / 'keywords.db')
    store.save([result])
    assert store.list() == [result]


def test_title_zero_is_exact_only_for_covered_period(monkeypatch):
    date = (datetime.now(timezone(timedelta(hours=9))).date() - timedelta(days=7)).strftime('%Y%m%d')
    monkeypatch.setattr(analysis, 'related_keywords', lambda *args: {'keywordList': []})
    search = Mock(side_effect=lambda *args, start, **kwargs: {
        'items': [{'link': str(start + offset), 'postdate': date, 'title': '오르골 만들기'}
                  for offset in range(100)],
        'total': 2000,
    })
    monkeypatch.setattr(analysis, 'search_blog', search)

    result, = analysis.analyze('수원 오르골', {}, {}, threading.Event())

    assert search.call_count == 1
    assert result.count_30 == 100 and not result.error
    assert (result.title_count_7, result.title_count_30) == (0, 0)
    assert result.title_exact_7 and not result.title_exact_30
    assert result.competition_publications == 0


def test_missing_title_is_not_a_match(monkeypatch):
    today = datetime.now(timezone(timedelta(hours=9))).date()
    monkeypatch.setattr(analysis, 'related_keywords', lambda *args: {'keywordList': []})
    monkeypatch.setattr(analysis, 'search_blog', lambda *args, **kwargs: {
        'items': [
            {'link': 'a', 'postdate': today.strftime('%Y%m%d'), 'title': '오르골'},
            {'link': 'b', 'postdate': (today - timedelta(days=15)).strftime('%Y%m%d')},
        ],
        'total': 2,
    })

    result, = analysis.analyze('오르골', {}, {}, threading.Event())

    assert result.exact_7 and result.exact_30 and result.status == 'complete'
    assert (result.title_count_7, result.title_count_30) == (1, 1)
    assert result.title_exact_7 and result.title_exact_30
    assert result.competition_publications == 1


def test_legacy_saved_keyword_has_no_title_measurement(tmp_path):
    store = KeywordStorage(tmp_path / 'keywords.db')
    legacy = {'keyword': '오르골', 'key': '오르골', 'seed': '수원', 'count_30': 100, 'exact_30': True}
    with closing(sqlite3.connect(store.path)) as db, db:
        db.execute('INSERT INTO keywords (key, data) VALUES (?, ?)', (legacy['key'], json.dumps(legacy)))

    result, = store.list()

    assert result.count_30 == 100 and result.exact_30
    assert result.title_count_7 is None and result.title_count_30 is None
    assert not result.title_exact_7 and not result.title_exact_30
