import threading
from datetime import datetime
from unittest.mock import Mock, call

import pytest

from source.keyword import analysis, clients


def ad_keyword(word, pc=None, mobile=None):
    return {'relKeyword': word, 'monthlyPcQcCnt': pc, 'monthlyMobileQcCnt': mobile}


def test_autocomplete_client_reads_naver_groups_without_credentials(monkeypatch):
    get = Mock(return_value={'items': [[['다이소 겨울장갑', '0']], [['다이소 겨울용품']]]})
    monkeypatch.setattr(clients, '_get', get)
    cancel = threading.Event()

    assert clients.autocomplete_keywords('다이소 겨울', cancel) == ['다이소 겨울장갑', '다이소 겨울용품']
    url, headers, params, event = get.call_args.args
    assert url == 'https://ac.search.naver.com/nx/ac'
    assert headers == {} and params['q'] == '다이소 겨울' and params['r_format'] == 'json'
    assert event is cancel
    get.return_value = {'items': [['not an item array']]}
    with pytest.raises(clients.ApiError, match='response'):
        clients.autocomplete_keywords('다이소 겨울', cancel)


def test_expansion_interleaves_sources_and_reserves_room_for_child_suggestions(monkeypatch):
    root = '다이소 겨울'
    root_suggestions = ['다이소 겨울장갑', '다이소 겨울용품', '다이소 겨울양말']
    lookup = Mock(side_effect=lambda word, _: root_suggestions if word == root else [f'{word} 가격'])
    monkeypatch.setattr(analysis, 'autocomplete_keywords', lookup)
    large_ads = [ad_keyword(f'광고 연관어 {index}', index, 0) for index in range(300)]

    def ads(word, *_):
        if word == root:
            return {'keywordList': [ad_keyword('다이소겨울', 0, 15), ad_keyword('다이소겨울용품', 19, 3), *large_ads]}
        return {'keywordList': []}

    search_ad = Mock(side_effect=ads)
    blog = Mock()
    monkeypatch.setattr(analysis, 'related_keywords', search_ad)
    monkeypatch.setattr(analysis, 'search_blog', blog)
    rows = analysis.discover(root, {}, threading.Event(), extra_candidates=['AI 겨울 후보'])
    found = {row.keyword: row for row in rows}

    assert len(rows) == analysis.DISCOVERY_LIMIT == 100
    assert rows[0].keyword == root and rows[0].monthly_bounds == (15, 15)
    assert set(root_suggestions) <= found.keys()
    assert '다이소 겨울장갑 가격' in found and 'AI 겨울 후보' in found
    assert set(found['다이소 겨울용품'].discovery_sources) == {'네이버 자동완성', '검색광고 연관어'}
    assert found['다이소 겨울용품'].monthly_bounds == (22, 22)
    assert found['다이소 겨울양말'].monthly_bounds == (0, None)
    assert all(row.status == 'unmeasured' and row.title_count_30 is None for row in rows)
    assert lookup.call_count == 5
    assert [entry.args[0] for entry in search_ad.call_args_list[:5]] == [
        entry.args[0] for entry in lookup.call_args_list
    ]
    assert all(len(entry.args[0].split(',')) <= 5 for entry in search_ad.call_args_list[5:])
    blog.assert_not_called()


def test_merged_candidate_prefers_autocomplete_spelling_for_title_matching(monkeypatch):
    root = '다이소 겨울'
    monkeypatch.setattr(analysis, 'autocomplete_keywords', lambda word, _: [
        '다이소 겨울모자', '다이소 겨울장갑',
    ] if word == root else [])
    monkeypatch.setattr(analysis, 'related_keywords', lambda word, *_: {'keywordList': [
        ad_keyword('다이소겨울장갑', 10, 0),
    ] if word == root else []})

    rows = analysis.discover(root, {}, threading.Event())

    assert [row.keyword for row in rows] == [root, '다이소 겨울모자', '다이소 겨울장갑']
    assert rows[2].monthly_bounds == (10, 10)
    assert rows[2].discovery_sources == ['검색광고 연관어', '네이버 자동완성']


def test_volume_lookup_batches_only_missing_values_and_keeps_zero_and_unknown_distinct(monkeypatch):
    root = '다이소 겨울'
    suggestions = ['다이소 겨울장갑', '다이소 겨울용품', '다이소 겨울모자',
                   '다이소 겨울신발', '다이소 겨울양말', '다이소 겨울옷']
    monkeypatch.setattr(analysis, 'autocomplete_keywords', lambda word, _: suggestions if word == root else [])

    def ads(word, *_):
        if word == root:
            return {'keywordList': [ad_keyword('다이소겨울', 0, 0), ad_keyword('다이소겨울용품', None, 200)]}
        if ',' in word:
            return {'keywordList': [ad_keyword('다이소겨울장갑', 0, 0), ad_keyword('다이소겨울용품', 18, None),
                                    ad_keyword('배치 밖 연관어', 900, 0)]}
        return {'keywordList': []}

    search_ad = Mock(side_effect=ads)
    monkeypatch.setattr(analysis, 'related_keywords', search_ad)
    rows = {row.keyword: row for row in analysis.discover(root, {}, threading.Event())}

    assert set(rows) == {root, *suggestions}
    assert rows[root].monthly_bounds == rows['다이소 겨울장갑'].monthly_bounds == (0, 0)
    assert rows['다이소 겨울용품'].monthly_bounds == (218, 218)
    assert rows['다이소 겨울모자'].monthly_bounds == (0, None)
    assert rows['다이소 겨울모자'].search_keyword_matched is False
    assert [entry.args[0].split(',') for entry in search_ad.call_args_list[5:]] == [suggestions[:5], suggestions[5:]]


@pytest.mark.parametrize('failed_provider', ['autocomplete_keywords', 'related_keywords'])
def test_one_failed_provider_leaves_other_candidates_and_reports_once(monkeypatch, failed_provider):
    root = '다이소 겨울'
    autocomplete = Mock(side_effect=lambda word, _: ['다이소 겨울모자'] if word == root else [])
    ads = Mock(side_effect=lambda word, *_: {'keywordList': [ad_keyword('다이소 겨울장갑', 0, 20)]}
               if word == root else {'keywordList': []})
    monkeypatch.setattr(analysis, 'autocomplete_keywords', autocomplete)
    monkeypatch.setattr(analysis, 'related_keywords', ads)
    failed = Mock(side_effect=clients.ApiError('network'))
    monkeypatch.setattr(analysis, failed_provider, failed)
    notice = Mock()

    rows = analysis.discover(root, {}, threading.Event(), on_notice=notice)

    assert [row.keyword for row in rows] == [
        root, '다이소 겨울장갑' if failed_provider == 'autocomplete_keywords' else '다이소 겨울모자',
    ]
    failed.assert_called_once()
    notice.assert_called_once()
    if failed_provider == 'related_keywords':
        assert rows[1].search_keyword_matched is None
        assert rows[1].monthly_bounds == (0, None)


def test_canceled_discovery_performs_no_network_calls(monkeypatch):
    autocomplete, ads, blog = Mock(), Mock(), Mock()
    monkeypatch.setattr(analysis, 'autocomplete_keywords', autocomplete)
    monkeypatch.setattr(analysis, 'related_keywords', ads)
    monkeypatch.setattr(analysis, 'search_blog', blog)
    cancel = threading.Event()
    cancel.set()

    assert analysis.discover('다이소 겨울', {}, cancel) == []
    assert analysis.measure_candidates([], {}, cancel) == []
    autocomplete.assert_not_called()
    ads.assert_not_called()
    blog.assert_not_called()


def test_measure_candidates_uses_cached_volume_and_queries_only_selected_once(monkeypatch):
    root = '다이소 겨울'
    monkeypatch.setattr(analysis, 'autocomplete_keywords', lambda word, _: [] if word != root else ['다이소 겨울모자'])
    ads = Mock(side_effect=lambda word, *_: {'keywordList': [ad_keyword(word, 10, 20)]})
    day = datetime.now(analysis.KOREA).strftime('%Y%m%d')
    blog = Mock(return_value={'total': 1, 'items': [{'postdate': day, 'title': '다이소 겨울모자 추천'}]})
    monkeypatch.setattr(analysis, 'related_keywords', ads)
    monkeypatch.setattr(analysis, 'search_blog', blog)
    cancel = threading.Event()
    _seed, chosen = analysis.discover(root, {}, cancel)
    assert chosen.keyword == '다이소 겨울모자' and chosen.monthly_bounds == (30, 30)
    ads.reset_mock()
    blog.assert_not_called()

    rows = analysis.measure_candidates([chosen, chosen], {}, cancel)

    assert blog.call_args_list == [call(chosen.keyword, {}, cancel, start=1, display=100, sort='date')]
    ads.assert_not_called()
    assert len(rows) == 1 and rows[0].competition_publications == 1
    assert rows[0].monthly_bounds == (30, 30)
    assert rows[0].discovery_sources == chosen.discovery_sources
    assert chosen.status == 'unmeasured' and chosen.title_count_30 is None
