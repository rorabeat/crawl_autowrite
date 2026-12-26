import re
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from html import unescape

from .clients import ApiError, related_keywords, search_blog


_HIGHLIGHT_TAG = re.compile(r'</?b\s*>', re.IGNORECASE)


def normalize(text):
    return ' '.join(text.split()).casefold()


def keyword_match_key(text):
    return ''.join(text.split()).casefold()


def count_value(value):
    if isinstance(value, bool):
        return None
    text = str(value).strip()
    try:
        count = int(text.replace(',', ''))
    except ValueError:
        return '< 10' if text.replace(' ', '') == '<10' else None
    return count if count >= 0 else None


def search_volume_bounds(pc, mobile):
    counts = (pc, mobile)
    lower = sum(count for count in counts if type(count) is int)
    if any(type(count) is not int and count != '< 10' for count in counts):
        return lower, None
    return lower, lower + 9 * counts.count('< 10')


@dataclass
class KeywordResult:
    keyword: str
    key: str
    seed: str
    pc: object = None
    mobile: object = None
    count_7: int = 0
    count_30: int = 0
    exact_7: bool = False
    exact_30: bool = False
    checked_at: str = ''
    status: str = 'complete'
    error: str = ''
    title_count_7: int | None = None
    title_count_30: int | None = None
    title_exact_7: bool = False
    title_exact_30: bool = False
    direct_count: int | None = None
    direct_sample: int | None = None
    direct_unclear: int = 0
    search_keyword_matched: bool | None = None

    @property
    def monthly_bounds(self):
        return search_volume_bounds(self.pc, self.mobile)

    @property
    def competition(self):
        lower, upper = self.monthly_bounds
        if lower == upper:
            return self.competition_upper_bound
        return None

    @property
    def competition_upper_bound(self):
        lower, upper = self.monthly_bounds
        if self.status == 'complete' and self.exact_30 and upper is not None and lower > 0:
            return 100 * self.count_30 / lower
        return None

    def to_dict(self):
        return asdict(self)


def top_blog_snippets(word, credentials, cancel):
    page = search_blog(word, credentials, cancel, display=10, sort='sim')
    if (not isinstance(page, dict) or not isinstance(page.get('items'), list)
            or type(page.get('total')) is not int or page['total'] < 0):
        raise ApiError('response')
    expected = min(page['total'], 10)
    if len(page['items']) < expected:
        raise ApiError('response')
    snippets = []
    seen = set()
    for item in page['items'][:expected]:
        if not isinstance(item, dict) or not isinstance(item.get('link'), str) or not item['link'].strip():
            raise ApiError('response')
        link = item['link'].strip()
        if link in seen:
            continue
        seen.add(link)
        snippet = {}
        for field, limit in (('title', 300), ('description', 600)):
            value = item.get(field)
            snippet[field] = (' '.join(unescape(_HIGHLIGHT_TAG.sub('', value)).split())[:limit]
                              if isinstance(value, str) else '')
        snippets.append(snippet)
    return snippets


def _keyword_rows(hints, credentials, cancel):
    data = related_keywords(hints, credentials, cancel)
    if not isinstance(data, dict) or not isinstance(data.get('keywordList'), list):
        raise ApiError('response')
    for item in data['keywordList']:
        if isinstance(item, dict) and isinstance(item.get('relKeyword'), str) and item['relKeyword'].strip():
            yield (item['relKeyword'].strip(), count_value(item.get('monthlyPcQcCnt')),
                   count_value(item.get('monthlyMobileQcCnt')))


def _related_records(term, credentials, cancel):
    seed_key = normalize(term)
    records = {seed_key: (term.strip(), None, None, False)}
    for word, pc, mobile in _keyword_rows(term, credentials, cancel):
        key = normalize(word)
        if keyword_match_key(word) == keyword_match_key(term):
            if records[seed_key][1:3] == (None, None):
                records[seed_key] = (term.strip(), pc, mobile, True)
        elif key not in records:
            records[key] = (word, pc, mobile, True)
    return records


def _candidate_records(candidates, credentials, cancel):
    records = {}
    batch_size = 5  # SearchAd keywordstool accepts up to five hint keywords per request.
    for start in range(0, len(candidates), batch_size):
        batch = candidates[start:start + batch_size]
        volumes = {}
        for word, pc, mobile in _keyword_rows(','.join(batch), credentials, cancel):
            key = keyword_match_key(word)
            if volumes.get(key, (None, None)) == (None, None):
                volumes[key] = (pc, mobile)
        for word in batch:
            key = keyword_match_key(word)
            pc, mobile = volumes.get(key, (None, None))
            records[normalize(word)] = (word, pc, mobile, key in volumes)
    return records


def analyze(term, search_credentials, ad_credentials, cancel, on_result=lambda x: None, on_progress=lambda *x: None,
            *, maximum_volume=0, candidates=None):
    if not term.strip() or ',' in term:
        raise ValueError('대표어 하나를 입력해 주세요. 쉼표는 사용할 수 없습니다.')
    korea = timezone(timedelta(hours=9))
    today = datetime.now(korea).date()
    week_start = today - timedelta(days=6)
    month_start = today - timedelta(days=29)
    records = (_related_records(term, ad_credentials, cancel) if candidates is None
               else _candidate_records(candidates, ad_credentials, cancel))
    if maximum_volume:
        # Numeric counts alone can prove the total is over the cap even if one device count is unknown.
        records = {
            key: record for key, record in records.items()
            if search_volume_bounds(record[1], record[2])[0] <= maximum_volume
        }
    on_progress(0, len(records))
    results = []
    for index, (key, (word, pc, mobile, matched)) in enumerate(records.items()):
        if cancel.is_set():
            break
        result = KeywordResult(word, key, term, pc, mobile, checked_at=datetime.now(korea).isoformat(),
                               search_keyword_matched=matched)
        tokens = normalize(word).split()
        seen = {}
        title_matches = {}
        incomplete = False
        ended = False
        boundary7 = False
        try:
            for start in range(1, 1000, 100):
                if cancel.is_set():
                    raise ApiError('cancelled')
                page = search_blog(word, search_credentials, cancel, start=start)
                if (not isinstance(page, dict) or not isinstance(page.get('items'), list)
                        or type(page.get('total')) is not int or page['total'] < 0):
                    raise ApiError('response')
                items = page['items']
                older = False
                for item in items:
                    if not isinstance(item, dict):
                        incomplete = True
                        continue
                    link = item.get('link')
                    postdate = item.get('postdate')
                    if (not isinstance(link, str) or not link.strip()
                            or not isinstance(postdate, str) or len(postdate) != 8):
                        incomplete = True
                        continue
                    try:
                        day = datetime.strptime(postdate, '%Y%m%d').date()
                    except ValueError:
                        incomplete = True
                        continue
                    if day < week_start:
                        boundary7 = True
                    if day < month_start:
                        older = True
                    if day > today:
                        continue
                    if link not in seen:
                        seen[link] = day
                        if day >= month_start:
                            result.count_30 += 1
                            if day >= week_start:
                                result.count_7 += 1
                    if seen[link] >= month_start and not title_matches.get(link):
                        title = item.get('title')
                        if isinstance(title, str):
                            cleaned_title = normalize(unescape(_HIGHLIGHT_TAG.sub('', title)))
                            if cleaned_title:
                                title_matches[link] = all(token in cleaned_title for token in tokens)
                if older or start + len(items) - 1 >= page['total']:
                    ended = True
                    break
                if len(items) < 100:
                    incomplete = True
                    break
            result.exact_7 = not incomplete and (ended or boundary7)
            result.exact_30 = not incomplete and ended
            result.title_count_7 = 0
            result.title_count_30 = 0
            result.title_exact_7 = result.exact_7
            result.title_exact_30 = result.exact_30
            for link, day in seen.items():
                if day < month_start:
                    continue
                matched = title_matches.get(link)
                if matched is None:
                    result.title_exact_30 = False
                    if day >= week_start:
                        result.title_exact_7 = False
                elif matched:
                    result.title_count_30 += 1
                    if day >= week_start:
                        result.title_count_7 += 1
            if not result.exact_30 or not result.exact_7:
                result.status = 'incomplete'
                result.error = 'invalid_data' if incomplete else 'page_limit'
        except ApiError as exc:
            if exc.kind == 'cancelled':
                break
            if exc.kind == 'authentication':
                raise
            result.status = 'error'
            result.error = exc.kind
        results.append(result)
        on_result(result)
        on_progress(index + 1, len(records))
    return results




