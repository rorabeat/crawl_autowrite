import base64
import hashlib
import hmac
import time

import requests


class ApiError(Exception):
    def __init__(self, kind):
        self.kind = kind
        super().__init__(kind)


def _get(url, headers, params, cancel):
    for attempt in range(3):
        if cancel.is_set():
            raise ApiError('cancelled')
        try:
            response = requests.get(url, headers=headers, params=params, timeout=10, allow_redirects=False)
        except requests.RequestException:
            raise ApiError('network') from None
        if response.status_code in (401, 403):
            raise ApiError('authentication')
        if response.status_code == 429 or response.status_code >= 500:
            if attempt < 2:
                try:
                    delay = min(30, max(0, float(response.headers.get('Retry-After', 2 ** attempt))))
                except ValueError:
                    delay = 2 ** attempt
                if cancel.wait(delay):
                    raise ApiError('cancelled')
                continue
            raise ApiError('rate_limit' if response.status_code == 429 else 'server')
        if not 200 <= response.status_code < 300:
            raise ApiError('request')
        try:
            return response.json()
        except ValueError:
            raise ApiError('response') from None


def search_blog(query, credentials, cancel, start=1, display=100, *, sort='date'):
    if not 1 <= start <= 1000 or not 1 <= display <= 100:
        raise ValueError('invalid pagination')
    if sort not in ('date', 'sim'):
        raise ValueError('invalid blog search sort')
    headers = {
        'X-NCP-APIGW-API-KEY-ID': credentials['client_id'],
        'X-NCP-APIGW-API-KEY': credentials['client_secret'],
    }
    params = {'query': query, 'sort': sort, 'display': display, 'start': start}
    return _get('https://naverapihub.apigw.ntruss.com/search/v1/blog', headers, params, cancel)


def related_keywords(query, credentials, cancel):
    timestamp = str(int(time.time() * 1000))
    signature = base64.b64encode(hmac.new(credentials['secret_key'].encode(), f'{timestamp}.GET./keywordstool'.encode(), hashlib.sha256).digest()).decode()
    headers = {'X-Timestamp': timestamp, 'X-API-KEY': credentials['api_key'], 'X-Customer': str(credentials['customer_id']), 'X-Signature': signature}
    return _get('https://api.searchad.naver.com/keywordstool', headers, {'hintKeywords': ''.join(query.split()), 'showDetail': '1'}, cancel)


def autocomplete_keywords(query, cancel):
    params = {
        'q': query, 'con': 0, 'frm': 'nv', 'ans': 2, 'r_format': 'json',
        'r_enc': 'UTF-8', 'r_unicode': 0, 't_koreng': 1,
    }
    data = _get('https://ac.search.naver.com/nx/ac', {}, params, cancel)
    groups = data.get('items') if isinstance(data, dict) else None
    if not isinstance(groups, list) or any(not isinstance(group, list) for group in groups):
        raise ApiError('response')
    suggestions = []
    for group in groups:
        for row in group:
            if not isinstance(row, list) or not row or not isinstance(row[0], str):
                raise ApiError('response')
            suggestions.append(row[0])
    return suggestions


def check_connection(service, values, cancel):
    try:
        if service in ('search', 'naver_search'):
            data = search_blog('테스트', values, cancel, display=1)
            if not isinstance(data, dict) or not isinstance(data.get('items'), list):
                return 'response'
        else:
            data = related_keywords('테스트', values, cancel)
            if not isinstance(data, dict) or not isinstance(data.get('keywordList'), list):
                return 'response'
        return 'success'
    except KeyError:
        return 'missing'
    except ApiError as exc:
        return exc.kind

