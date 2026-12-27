import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from html import unescape
from itertools import zip_longest

from .clients import ApiError, autocomplete_keywords, related_keywords, search_blog


_HTML_TAG = re.compile(r'<[^>]+>')
BLOG_SAMPLE_LIMIT = 100
DISCOVERY_LIMIT = 100
DISCOVERY_CHILD_LIMIT = 4
SEARCH_AD_BATCH_SIZE = 5
KOREA = timezone(timedelta(hours=9))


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
    blog_sample_limit: int | None = None
    discovery_sources: list[str] = field(default_factory=list)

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
        publications = self.competition_publications
        if publications is not None and upper is not None and lower > 0:
            return 100 * publications / lower
        return None

    @property
    def competition_publications(self):
        if self.status == 'complete' and (self.blog_sample_limit is not None or self.title_exact_30):
            return self.title_count_30
        return None

    def to_dict(self):
        return asdict(self)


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
    for start in range(0, len(candidates), SEARCH_AD_BATCH_SIZE):
        batch = candidates[start:start + SEARCH_AD_BATCH_SIZE]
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


def _validate_term(term):
    if not term.strip() or ',' in term:
        raise ValueError('대표어 하나를 입력해 주세요. 쉼표는 사용할 수 없습니다.')


def _candidate_word(value):
    if isinstance(value, str) and value.isprintable() and ',' not in value:
        word = ' '.join(value.split())
        if 1 <= len(word) <= 80:
            return word
    return ''


def _save_volume(volumes, key, pc, mobile):
    old_pc, old_mobile = volumes.get(key, (None, None))
    volumes[key] = (pc if pc is not None else old_pc, mobile if mobile is not None else old_mobile)


def _candidate_stream(suggestions, related):
    for autocomplete, ad_word in zip_longest(suggestions, related):
        if autocomplete is not None:
            yield autocomplete, '네이버 자동완성'
        if ad_word is not None:
            yield ad_word, '검색광고 연관어'


def discover(term, ad_credentials, cancel, on_result=lambda result: None, on_progress=lambda done, total: None,
             *, on_notice=lambda message: None, maximum_volume=0, extra_candidates=None):
    _validate_term(term)
    candidates = {}
    volumes = {}
    unavailable = set()
    reported = set()

    def read(provider, loader):
        if cancel.is_set() or provider in unavailable:
            return None
        try:
            return list(loader())
        except ApiError as error:
            if error.kind == 'cancelled':
                return None
            if provider not in reported:
                on_notice(f'{provider} 일부 확인 실패 · 가능한 후보는 계속 표시합니다.')
                reported.add(provider)
            if error.kind in {'authentication', 'network', 'rate_limit', 'server'}:
                unavailable.add(provider)
            return None

    def add(value, source):
        word = _candidate_word(value)
        if not word:
            return
        key = keyword_match_key(word)
        if key not in candidates:
            if len(candidates) >= DISCOVERY_LIMIT:
                return
            candidates[key] = (word, [])
        sources = candidates[key][1]
        if source == '네이버 자동완성' and '네이버 자동완성' not in sources and '대표 키워드' not in sources:
            candidates[key] = (word, sources)
        if source not in sources:
            sources.append(source)

    def expand(query):
        suggestions = read('네이버 자동완성', lambda: autocomplete_keywords(query, cancel)) or []
        ads = read('네이버 검색광고', lambda: _keyword_rows(query, ad_credentials, cancel)) or []
        for word, pc, mobile in ads:
            _save_volume(volumes, keyword_match_key(word), pc, mobile)
        return list(_candidate_stream(suggestions, (word for word, _pc, _mobile in ads)))

    term = term.strip()
    add(term, '대표 키워드')
    root_rows = expand(term)
    seed_key = keyword_match_key(term)
    children = {}
    for word, _source in root_rows:
        word = _candidate_word(word)
        key = keyword_match_key(word)
        if key and key != seed_key:
            children.setdefault(key, word)
            if len(children) == DISCOVERY_CHILD_LIMIT:
                break
    child_rows = [expand(word) for word in children.values() if not cancel.is_set()]
    extras = ((word, 'AI 후보') for word in extra_candidates or ())
    for group in zip_longest(root_rows, extras, *child_rows):
        for row in group:
            if row is not None:
                add(*row)

    missing = []
    for key, (word, _sources) in candidates.items():
        pc, mobile = volumes.get(key, (None, None))
        if (None in (pc, mobile)
                and (not maximum_volume or search_volume_bounds(pc, mobile)[0] <= maximum_volume)):
            missing.append(word)
    unmatched = set()
    for start in range(0, len(missing), SEARCH_AD_BATCH_SIZE):
        if cancel.is_set() or '네이버 검색광고' in unavailable:
            break
        batch = missing[start:start + SEARCH_AD_BATCH_SIZE]
        requested = {keyword_match_key(word) for word in batch}
        matches = read('네이버 검색광고', lambda: _keyword_rows(','.join(batch), ad_credentials, cancel))
        if matches is None:
            continue
        for word, pc, mobile in matches:
            key = keyword_match_key(word)
            if key in requested:
                _save_volume(volumes, key, pc, mobile)
        unmatched.update(requested - volumes.keys())

    results = []
    for key, (word, sources) in candidates.items():
        pc, mobile = volumes.get(key, (None, None))
        if maximum_volume and search_volume_bounds(pc, mobile)[0] > maximum_volume:
            continue
        results.append(KeywordResult(word, normalize(word), term, pc, mobile, status='unmeasured',
                                     search_keyword_matched=True if key in volumes else False if key in unmatched else None,
                                     discovery_sources=sources))
    on_progress(0, len(results))
    emitted = []
    for index, result in enumerate(results, 1):
        if cancel.is_set():
            break
        emitted.append(result)
        on_result(result)
        on_progress(index, len(results))
    return emitted


def _count_blog_sample(result, page, today, week_start, month_start):
    if (not isinstance(page, dict) or not isinstance(page.get('items'), list)
            or type(page.get('total')) is not int or page['total'] < len(page['items'])):
        raise ApiError('response')
    items = page['items'][:BLOG_SAMPLE_LIMIT]
    tokens = normalize(result.keyword).split()
    links = set()
    invalid_row = False
    missing_link = False
    crossed_week = False
    crossed_month = False
    result.title_count_30 = 0
    result.title_count_7 = 0
    for item in items:
        if not isinstance(item, dict):
            invalid_row = True
            continue
        postdate = str(item.get('postdate', ''))
        if len(postdate) != 8:
            invalid_row = True
            continue
        try:
            day = datetime.strptime(postdate, '%Y%m%d').date()
        except ValueError:
            invalid_row = True
            continue
        if day < week_start:
            crossed_week = True
        if day < month_start:
            crossed_month = True
            break
        if day > today:
            continue
        # The legacy title metric counts matching rows regardless of their links.
        title = unescape(_HTML_TAG.sub('', str(item.get('title') or ''))).casefold()
        if all(token in title for token in tokens):
            result.title_count_30 += 1
            result.title_count_7 += day >= week_start
        link = item.get('link')
        if not isinstance(link, str) or not link.strip():
            missing_link = True
        elif (link := link.strip()) not in links:
            links.add(link)
            result.count_30 += 1
            result.count_7 += day >= week_start

    exhausted = len(items) >= page['total']
    if not crossed_month and len(items) < min(page['total'], BLOG_SAMPLE_LIMIT):
        invalid_row = True
    result.title_exact_7 = not invalid_row and (exhausted or crossed_week)
    result.title_exact_30 = not invalid_row and (exhausted or crossed_month)
    result.exact_7 = result.title_exact_7 and not missing_link
    result.exact_30 = result.title_exact_30 and not missing_link
    if invalid_row:
        result.status = 'incomplete'
        result.error = 'invalid_data'


def analyze(term, search_credentials, ad_credentials, cancel, on_result=lambda x: None, on_progress=lambda *x: None,
            *, maximum_volume=0, candidates=None):
    _validate_term(term)
    records = (_related_records(term, ad_credentials, cancel) if candidates is None
               else _candidate_records(candidates, ad_credentials, cancel))
    if maximum_volume:
        # Numeric counts alone can prove the total is over the cap even if one device count is unknown.
        records = {
            key: record for key, record in records.items()
            if search_volume_bounds(record[1], record[2])[0] <= maximum_volume
        }
    rows = [KeywordResult(word, key, term, pc, mobile, search_keyword_matched=matched)
            for key, (word, pc, mobile, matched) in records.items()]
    return _measure_rows(rows, search_credentials, cancel, on_result, on_progress)


def measure_candidates(candidates, search_credentials, cancel, on_result=lambda result: None,
                       on_progress=lambda done, total: None):
    unique = {}
    for candidate in candidates:
        unique.setdefault(keyword_match_key(candidate.keyword), candidate)
    return _measure_rows(list(unique.values()), search_credentials, cancel, on_result, on_progress)


def _measure_rows(rows, search_credentials, cancel, on_result, on_progress):
    today = datetime.now(KOREA).date()
    week_start = today - timedelta(days=6)
    month_start = today - timedelta(days=29)
    on_progress(0, len(rows))
    results = []
    for index, row in enumerate(rows, 1):
        if cancel.is_set():
            break
        result = KeywordResult(row.keyword, row.key, row.seed, row.pc, row.mobile,
                               checked_at=datetime.now(KOREA).isoformat(),
                               search_keyword_matched=row.search_keyword_matched,
                               blog_sample_limit=BLOG_SAMPLE_LIMIT, discovery_sources=row.discovery_sources.copy())
        try:
            page = search_blog(row.keyword, search_credentials, cancel, start=1, display=BLOG_SAMPLE_LIMIT, sort='date')
            if cancel.is_set():
                break
            _count_blog_sample(result, page, today, week_start, month_start)
        except ApiError as exc:
            if exc.kind == 'cancelled':
                break
            if exc.kind == 'authentication':
                raise
            result.status = 'error'
            result.error = exc.kind
        results.append(result)
        on_result(result)
        on_progress(index, len(rows))
    return results




