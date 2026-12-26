# 구현 기능: F003, F005, F006, F008, F012
"""네이버 블로그 글쓰기 에디터 조작 모듈.

글쓰기 페이지 진입/초기화, 제목/본문 입력, 발행 처리를 담당한다.
"""

from __future__ import annotations

import re
import sys
import unicodedata
from hashlib import sha256
from contextlib import contextmanager
from pathlib import Path
from time import monotonic
from typing import Any
from urllib.parse import unquote, urlparse
from uuid import uuid4

from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeoutError

from image_uploader import UploadConfirmationTimeout, upload_image
from md_parser import (
    ParsedMarkdown, deduplicate_source_links, extract_markdown_images, link_url_key as _link_url_key, source_link_key,
)
from naver_login import DEFAULT_TIMEOUT_MS
from table_parser import MarkdownTable, split_body_blocks

WRITE_URL_TEMPLATE = "https://blog.naver.com/{blog_id}?Redirect=Write&"
OPTIONAL_POPUP_SELECTORS = (".se-popup-button-cancel", ".se-help-panel-close-button")
POPUP_CHECK_TIMEOUT_MS = 3_000
TITLE_SECTION_SELECTOR = ".se-section-documentTitle:visible"
EDITOR_CONTROL_TIMEOUT_MS = 10_000
EDITOR_OPEN_MAX_ATTEMPTS = 3
TYPE_DELAY_MS = 30
BODY_TEXT_TYPE_DELAY_MS = 1
# 소제목 입력 직후 안전 대기(ms). image_uploader.UPLOAD_SAFETY_DELAY_MS와 같은 이유 —
# 소제목 문단이 끝난 직후 곧바로 다음 줄을 타이핑하면 에디터가 새 문단을 아직 완전히
# 안정시키지 못한 상태라 type()이 멈추는 문제가 실측 확인됐다(md의 문단 구분용 빈 줄을
# 건너뛰게 하면서 우연히 있던 완충 시간이 사라진 것).
HEADING_SAFETY_DELAY_MS = 500
# 인용구(소제목) 서식 적용 직후 안전 대기(ms). _apply_quotation_line 클릭 직후
# 곧바로 타이핑하면 에디터가 인용구 컴포넌트를 아직 완전히 생성하지 못한 상태라
# 글자가 일부 누락되는 현상이 실측 확인됐다(사용자 보고).
HEADING_FORMAT_APPLY_DELAY_MS = 1_000
PUBLISHED_URL_PATTERN = re.compile(r"blog\.naver\.com/[^/]+/\d+")
HEADING_PREFIX = "## "
SUBHEADING_STYLE_TIMEOUT_MS = 3_000
# 실측 DOM(라이브 디버깅으로 직접 확인): 인용구 스타일 옵션(인용구 2 = 버티컬 라인형)은
# button[data-group="documentToolbar"][data-name="quotation"][data-role="option"][data-value="quotation_line"]
# 형태다. data-role="option"이 없는 버튼이 트리거인데, 이 조건을 만족하는 버튼이
# 실제로는 "두 개" 있다 — (1) data-value="default"에 aria-haspopup="false"인 "인용구
# 추가"(퀵버튼, 클릭하면 드롭다운 없이 바로 기본 인용구가 삽입됨), (2) aria-haspopup="true"인
# "인용구 선택"(진짜 드롭다운 트리거). :not([data-role="option"])만으로는 이 둘을 구분하지
# 못해 .first가 (1)을 집어 클릭해버렸고, 그 결과 드롭다운 자체가 안 열려 옵션 버튼을 못 찾고
# 타임아웃이 났다(실측 확인 — main.py 라이브 실행 크래시 재현 후 디버그 스크립트로 DOM
# 덤프해서 확인). aria-haspopup="true" 조건을 추가해 (2)만 고른다.
QUOTATION_TRIGGER_SELECTOR = (
    '[data-group="documentToolbar"][data-name="quotation"]'
    ':not([data-role="option"])[aria-haspopup="true"]'
)
QUOTATION_LINE_OPTION_SELECTOR = (
    '[data-group="documentToolbar"][data-name="quotation"]'
    '[data-role="option"][data-value="quotation_line"]'
)
# 인용구는 텍스트 문단이 아니라 이미지처럼 독립된 se-component다(실측 확인). 안에서
# Enter를 아무리 눌러도(직접 확인함, 4번까지 시도) 컴포넌트를 못 벗어나고 인용구
# 내부에 새 줄만 계속 생긴다 — 출처 입력란까지 있는 하나의 블록이라 "끝"이 없다.
# 유일하게 확인된 탈출 방법은 컴포넌트의 bounding box 바로 아래 빈 영역을 마우스로
# 클릭하는 것(라이브 디버깅으로 확인 — 클릭 후 상단 문단 스타일 표시가 "인용구"에서
# "본문"으로 바뀌고, 그 지점에 새 일반 문단이 생겨 이어서 타이핑한 텍스트가 인용구
# 서식을 물려받지 않았다).
QUOTATION_COMPONENT_SELECTOR = ".se-component.se-quotation"
QUOTATION_EXIT_CLICK_MARGIN_PX = 15

# OG 카드는 선택한 문단을 대체하므로 제목 아래 별도 문단에서 변환한다.
# PDF 링크는 본문 입력 전에 제외한다.
LINK_PLACEHOLDER = "[링크 클릭]"
INLINE_MD_LINK_FULL_PATTERN = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
_LINE_LINK_PATTERN = re.compile(r"\[[^\]]+\]\(https?://[^)\s]+\)|https?://\S+")
# 단독 URL 뒤에 흔히 붙는(마크다운 문법이 아닌, 그냥 문장부호로 딸려온) 문자들 —
# URL 자체에는 포함시키지 않는다.
_TRAILING_URL_PUNCTUATION = ".,)]>\"'"
LINK_STYLE_TIMEOUT_MS = 5_000
# 네이버 링크 미리보기(OG) 조회는 외부 네트워크 요청이라 일시적으로 실패할 수 있어
# 돋보기(검색) 버튼을 최대 이 횟수만큼 다시 눌러본다(_apply_link 참조).
LINK_SEARCH_RETRY_COUNT = 2
LINK_PREVIEW_ERROR_TEXT = "링크 정보를 불러오는 데 실패했습니다"
_AFFILIATE_DISCLOSURE = re.compile(r"일정액의 수수료를 제공받을 수 있습니다|여행 커넥트 활동의 일환")
_AFFILIATE_DOMAINS = {"naver.me", "link.coupang.com", "naver.link"}
# 실측 DOM(사용자 제공): 링크 버튼은 documentToolbar의 oglink 버튼이고, 클릭하면 뜨는
# 팝업의 URL 입력창은 input.se-popup-oglink-input, 확인 버튼은
# button.se-popup-button-confirm이다. 라이브 디버깅으로 확인한 사실: 확인 버튼은
# URL 입력창에 값만 채운다고 활성화되지 않는다 — 입력창 오른쪽의 돋보기(검색,
# se-popup-oglink-button) 버튼을 눌러 OG 미리보기 카드를 불러와야 비로소
# disabled가 풀린다(과거 코드는 이 단계 없이 바로 확인을 눌러서 계속 비활성 상태로
# 타임아웃 났었다).
LINK_BUTTON_SELECTOR = '[data-group="documentToolbar"][data-name="oglink"]'
LINK_URL_INPUT_SELECTOR = "input.se-popup-oglink-input"
LINK_SEARCH_BUTTON_SELECTOR = "button.se-popup-oglink-button"
LINK_CONFIRM_BUTTON_SELECTOR = "button.se-popup-button-confirm"
LINK_POPUP_CLOSE_BUTTON_SELECTOR = "button.se-popup-close-button"
LINK_CARD_SELECTOR = ".se-component.se-oglink"

# 본문의 `**문구**` 마커는 제거하고 처음 다섯 곳에만 굵기와 글자색을 적용한다.
HIGHLIGHT_MARKER_PATTERN = re.compile(r"\*\*(.+?)\*\*")
HIGHLIGHT_MAX_COUNT = 5
HIGHLIGHT_COLOR_HEX = "#c90042"
HIGHLIGHT_TIMEOUT_MS = 2_000
FONT_COLOR_BUTTON_SELECTOR = (
    'button:is([data-name="font-color"], [data-name="text-color"], [data-name="fontColor"], '
    '[aria-label="글자색"], [title="글자색"], [aria-label="글자 색"], [title="글자 색"]):visible:enabled'
)
FONT_COLOR_SWATCH_SELECTOR = '.se-color-palette:visible'

# 좌표 조회만 DOM Range로 하고 실제 선택은 에디터가 인식하는 마우스 드래그로 만든다.
# 문단 전체에서 찾으면 같은 문구의 반복과 서식으로 나뉜 텍스트 노드를 모두 처리할 수 있다.
_FIND_TEXT_OCCURRENCE_JS = """
(phrase, occurrenceIndex, scroll) => {
    const sections = document.querySelectorAll('.se-section-text');
    let count = 0;
    for (const section of sections) {
        const paragraphs = section.querySelectorAll('.se-text-paragraph');
        for (const paragraph of paragraphs.length ? paragraphs : [section]) {
            const walker = document.createTreeWalker(paragraph, NodeFilter.SHOW_TEXT);
            const parts = [];
            let text = '';
            let node;
            while ((node = walker.nextNode())) {
                if (!node.length) continue;
                const start = text.length;
                text += node.data.replaceAll('\\u00a0', ' ');
                parts.push({ node, start, end: text.length });
            }
            let start = text.indexOf(phrase);
            while (start !== -1 && count++ !== occurrenceIndex) {
                start = text.indexOf(phrase, start + 1);
            }
            if (start === -1) continue;

            const end = start + phrase.length;
            const selected = parts.filter(part => part.start < end && part.end > start);
            const firstPart = selected[0];
            const lastPart = selected[selected.length - 1];
            const range = document.createRange();
            range.setStart(firstPart.node, start - firstPart.start);
            range.setEnd(lastPart.node, end - lastPart.start);
            if (scroll) paragraph.scrollIntoView({ behavior: 'instant', block: 'center', inline: 'nearest' });
            const rects = Array.from(range.getClientRects()).filter(rect => rect.width > 0);
            if (rects.length === 0) return null;
            const first = rects[0];
            const last = rects[rects.length - 1];
            const styles = selected
                .filter(part => text.slice(Math.max(part.start, start), Math.min(part.end, end)).trim())
                .map(part => getComputedStyle(part.node.parentElement));
            return {
                startX: first.left,
                startY: first.top + first.height / 2,
                endX: last.right,
                endY: last.top + last.height / 2,
                bold: styles.every(style => Number(style.fontWeight) >= 600),
                colors: [...new Set(styles.map(style => style.color))],
            };
        }
    }
    return null;
}
"""


class EditorError(Exception):
    """에디터 진입/조작 중 복구 불가능한 오류가 발생했을 때 발생한다."""


class LinkInsertionError(EditorError):
    def __init__(self, number: int, *, required: bool = False):
        self.number = number
        kind = '필수 제휴 링크' if required else '링크'
        super().__init__(f'{kind} {number}번 처리 결과를 확인하지 못했습니다. 작성 탭을 확인하세요.')


class ImageUploadTimeout(EditorError):
    """The upload may still finish in the original editor."""


IMAGE_UPLOAD_ATTEMPTS = 3


class NativeTableError(EditorError):
    """편집 가능한 표의 입력 또는 검증에 실패했다."""


TABLE_BUTTON_SELECTOR = 'button[data-group="documentToolbar"][data-name="table"]'
TABLE_COMPONENT_SELECTOR = '.se-component.se-table'
TABLE_ROWS_SELECTOR = 'table.se-table-content > tbody > tr'
TABLE_CELL_SELECTOR = 'td.se-cell'
TABLE_CONTROLS = {
    'row': '.se-cell-controlbar-row',
    'column': '.se-cell-controlbar-column',
}
TABLE_TIMEOUT_MS = 5_000


def _editor_error_detail(exc: Exception) -> str:
    """Describe known editor failures without copying Playwright DOM or URLs."""
    kind = type(exc).__name__
    if isinstance(exc, EditorError):
        return f'예외={kind}, 원인={exc}'
    if isinstance(exc, PlaywrightError):
        message = str(exc)
        for marker, reason in (
            ('strict mode violation', '여러 요소가 같은 선택자에 일치'),
            ('intercepts pointer events', '다른 요소가 마우스 조작을 가림'),
            ('not enabled', '버튼 비활성'),
            ('not visible', '요소가 보이지 않음'),
            ('not editable', '입력 영역이 편집 불가'),
            ('detached', '에디터에서 대상 요소가 분리됨'),
            ('Target page, context or browser has been closed', '탭 또는 Chrome 연결 종료'),
        ):
            if marker in message:
                return f'예외={kind}, 원인={reason}'
    return f'예외={kind}'


def _table_shape(table: Any) -> tuple[int, int]:
    counts = table.locator(TABLE_ROWS_SELECTOR).evaluate_all(
        '(rows, selector) => rows.map(row => row.querySelectorAll(selector).length)',
        TABLE_CELL_SELECTOR,
    )
    if not counts or not counts[0] or any(count != counts[0] for count in counts):
        raise EditorError(f'표의 행과 열을 확인할 수 없습니다 (행별 셀 개수={counts}).')
    return len(counts), counts[0]


def _wait_table_shape(table: Any, expected: tuple[int, int], page: Any) -> None:
    deadline = monotonic() + TABLE_TIMEOUT_MS / 1000
    while True:
        try:
            shape = _table_shape(table)
            if shape == expected:
                return
            observed = f'{shape[0]}행 {shape[1]}열'
        except EditorError as exc:
            observed = str(exc)
        if monotonic() >= deadline:
            break
        page.wait_for_timeout(200)
    raise EditorError(f'표 크기 변경 후 목표={expected[0]}행 {expected[1]}열, 관측={observed}')


def _table_control(frame: Any, table: Any, axis: str) -> Any:
    # SmartEditor can render controls as siblings/overlays of the table.
    selector = TABLE_CONTROLS[axis] + ':visible'
    local = table.locator(selector)
    return local if local.count() else frame.locator(selector)


def _click_table_control(button: Any) -> None:
    """Use a native click on an exposed point, avoiding overlapping resize handles."""
    button.scroll_into_view_if_needed(timeout=TABLE_TIMEOUT_MS)
    point = button.evaluate("""e => {
        const r = e.getBoundingClientRect();
        for (const y of [.5, .15, .85]) for (const x of [.5, .15, .85]) {
            const px = r.width*x - e.clientLeft, py = r.height*y - e.clientTop;
            if (px < 0 || py < 0) continue;
            const hit = document.elementFromPoint(r.x + r.width*x, r.y + r.height*y);
            if (hit && (hit === e || e.contains(hit))) return {x:px,y:py};
        }
        return null;
    }""")
    if point is None:
        raise EditorError('표 조절 버튼이 크기 조절 핸들에 가려져 있습니다.')
    button.click(position=point, timeout=TABLE_TIMEOUT_MS)


def _resize_native_table(frame: Any, table: Any, target: tuple[int, int], page: Any) -> None:
    for axis, index in (('row', 0), ('column', 1)):
        shape = _table_shape(table)
        while shape[index] != target[index]:
            action = '추가' if shape[index] < target[index] else '삭제'
            print(f'진단: 표 크기 조절 - 현재 {shape[0]}행 {shape[1]}열, 목표 {target[0]}행 {target[1]}열, 축={axis}, 동작={action}', flush=True)
            table.locator(TABLE_CELL_SELECTOR).first.click(timeout=TABLE_TIMEOUT_MS)
            control = _table_control(frame, table, axis)
            expected = list(shape)
            if shape[index] < target[index]:
                control.locator('button.se-cell-add-button:visible').last.click(timeout=TABLE_TIMEOUT_MS)
                expected[index] += 1
            else:
                _click_table_control(control.locator('button.se-cell-select-button:visible').last)
                # The context menu is an editor overlay, not necessarily a table child.
                frame.locator('button.se-context-menu-button-delete:visible').click(timeout=TABLE_TIMEOUT_MS)
                expected[index] -= 1
            _wait_table_shape(table, tuple(expected), page)
            shape = tuple(expected)


def _equalize_table_columns(frame: Any, table: Any) -> None:
    table.locator(TABLE_CELL_SELECTOR).first.click(timeout=TABLE_TIMEOUT_MS)
    control = _table_control(frame, table, 'row')
    select_all = table.locator('button.se-cell-select-all-button:visible')
    if select_all.count():
        _click_table_control(select_all)
    else:
        _click_table_control(control.locator('button.se-cell-select-button:visible').first)
    frame.locator('button.se-context-menu-button-equal-width:visible').click(timeout=TABLE_TIMEOUT_MS)
    frame.owner.page.keyboard.press('Escape')


def _table_column_fractions(rows: list[list[str]]) -> list[float]:
    """Allocate bounded widths; long outliers cannot consume the whole table."""
    count = len(rows[0])
    if count == 1:
        return [1.0]
    scores = []
    for column in range(count):
        lengths = sorted(sum(2 if unicodedata.east_asian_width(c) in ('W', 'F') else
                             .35 if c.isspace() else 1 for c in row[column]) for row in rows)
        typical = lengths[int((len(lengths) - 1) * .75)]
        scores.append(max(8, min(80, .75 * typical + .25 * lengths[-1])) ** .65)
    lower, upper = .5 / count, min(.75, 2 / count)
    fractions = [0.0] * count
    remaining = set(range(count))
    budget = 1.0
    while remaining:
        weight = sum(scores[i] for i in remaining)
        proposals = {i: budget * scores[i] / weight for i in remaining}
        bounded = {i: max(lower, min(upper, v)) for i, v in proposals.items()
                   if v < lower or v > upper}
        if not bounded:
            for i, v in proposals.items():
                fractions[i] = v
            break
        for i, value in bounded.items():
            fractions[i] = value
            budget -= value
            remaining.remove(i)
    return fractions


def _drag_table_boundary(frame: Any, table: Any, row: int, column: int,
                         axis: str, delta: float) -> None:
    page = frame.owner.page
    cell = table.locator(TABLE_ROWS_SELECTOR).nth(row).locator(TABLE_CELL_SELECTOR).nth(column)
    cell.scroll_into_view_if_needed(timeout=TABLE_TIMEOUT_MS)
    # Enter the cell so sticky toolbars cannot cover the intended drag row.
    cell.locator('.se-text-paragraph').first.dblclick(timeout=TABLE_TIMEOUT_MS)
    box = cell.bounding_box()
    if box is None:
        raise EditorError('표 크기 조절 위치를 확인하지 못했습니다.')
    x = box['x'] + (box['width'] - 1 if axis == 'width' else box['width'] / 2)
    y = box['y'] + (box['height'] / 2 if axis == 'width' else box['height'] - 1)
    page.mouse.move(x, y)
    page.wait_for_timeout(100)
    handle = table.locator(f'.se-cell-size-controlbar-{axis} button.se-cell-size-button')
    handle.wait_for(state='visible', timeout=TABLE_TIMEOUT_MS)
    bounds = handle.bounding_box()
    if bounds is None:
        raise EditorError('표 크기 조절 핸들을 확인하지 못했습니다.')
    if axis == 'width':
        x = bounds['x'] + bounds['width'] / 2
        y = max(bounds['y'] + 2, min(y, bounds['y'] + bounds['height'] - 2))
        if abs(x - (box['x'] + box['width'])) > 20:
            raise EditorError('선택한 열의 너비 조절 핸들이 아닙니다.')
    else:
        y = bounds['y'] + bounds['height'] / 2
        x = max(bounds['x'] + 2, min(x, bounds['x'] + bounds['width'] - 2))
        if abs(y - (box['y'] + box['height'])) > 20:
            raise EditorError('선택한 행의 높이 조절 핸들이 아닙니다.')
    position = {'x': x - bounds['x'], 'y': y - bounds['y']}
    # Unlike a raw mouse move, hover verifies that no floating toolbar covers
    # the resize handle and resolves its position again after any scrolling.
    handle.hover(position=position, timeout=TABLE_TIMEOUT_MS)
    bounds = handle.bounding_box()
    if bounds is None:
        raise EditorError('표 조절 핸들의 이동 후 위치를 확인하지 못했습니다.')
    x, y = bounds['x'] + position['x'], bounds['y'] + position['y']
    page.mouse.down()
    try:
        page.wait_for_timeout(80)
        page.mouse.move(x + (delta if axis == 'width' else 0),
                        y + (delta if axis == 'height' else 0), steps=12)
    finally:
        page.mouse.up()
    page.wait_for_timeout(150)


def _fit_table_columns(frame: Any, table: Any, rows: list[list[str]]) -> None:
    fractions = _table_column_fractions(rows)
    if len(fractions) == 1:
        return
    def widths():
        return table.locator(TABLE_ROWS_SELECTOR).first.locator(TABLE_CELL_SELECTOR).evaluate_all(
            'cells => cells.map(c => c.getBoundingClientRect().width)')
    initial = widths()
    if len(initial) != len(fractions) or any(width <= 0 for width in initial):
        raise EditorError(f'열 너비 조절 전 치수 확인 실패 (관측 너비={[round(v, 1) for v in initial]}px).')
    total = sum(initial)
    targets = [total * sum(fractions[:i + 1]) for i in range(len(fractions) - 1)]
    for attempt in range(3):
        current = widths()
        deltas = [target - sum(current[:i + 1]) for i, target in enumerate(targets)]
        if max(abs(d) for d in deltas) <= 3:
            break
        # Free space before expanding a neighbouring column.
        order = sorted(range(len(deltas)), key=lambda i: (deltas[i] >= 0, -i))
        for i in order:
            delta = targets[i] - sum(widths()[:i + 1])
            if abs(delta) > 3:
                row = min(attempt, len(rows) - 1)
                try:
                    _drag_table_boundary(frame, table, row, i, 'width', delta)
                except (EditorError, PlaywrightTimeoutError) as exc:
                    print(f'진단: 열 너비 조절 실패 - 시도={attempt + 1}/3, 열={i + 1}, 행={row + 1}, '
                          f'이동={delta:.1f}px, {_editor_error_detail(exc)}', flush=True)
    actual = widths()
    if len(actual) != len(fractions) or min(actual) <= 0 or abs(sum(actual) - total) > 3:
        raise EditorError(f'열 너비 조절 후 치수 확인 실패 (조절 전 전체 너비={total:.1f}px, '
                          f'관측 너비={[round(v, 1) for v in actual]}px).')
    if any(abs(sum(actual[:i + 1]) - t) > 4 for i, t in enumerate(targets)):
        print(f'진단: 표 경고 - 열 너비 목표 미달, 현재={[round(v, 1) for v in actual]}, 목표 경계={[round(v, 1) for v in targets]}', flush=True)
        print('진단: 현재 열 너비를 유지하고 셀 잘림을 검사합니다.', flush=True)
    print('진단: 적용된 열 너비 비율=' + '/'.join(str(round(v / total * 100)) for v in actual), flush=True)


def _fit_table_row_heights(frame: Any, table: Any) -> None:
    clipped = table.locator(TABLE_CELL_SELECTOR).evaluate_all('''cells => {
        const c = cells.find(cell => cell.scrollWidth > cell.clientWidth + 2);
        return c ? [c.parentElement.sectionRowIndex + 1, c.cellIndex + 1, c.scrollWidth - c.clientWidth] : null;
    }''')
    if clipped:
        row, column, overflow = clipped
        raise EditorError(f'표 셀 가로 잘림 (행={row}, 열={column}, 넘침={overflow}px).')
    rows = table.locator(TABLE_ROWS_SELECTOR)
    for index in range(rows.count()):
        for attempt in range(2):
            overflow = rows.nth(index).locator(TABLE_CELL_SELECTOR).evaluate_all('''cells => Math.max(0, ...cells.map(c => {
                const box = c.getBoundingClientRect();
                const content = c.querySelector('.se-module-text') || c.querySelector('.se-text-paragraph');
                return Math.max(c.scrollHeight-c.clientHeight-1, content ? content.getBoundingClientRect().bottom-box.bottom+5 : 0);
            }))''')
            if overflow <= 1:
                break
            if attempt:
                raise EditorError(f'표 {index + 1}행의 세로 잘림을 해소하지 못했습니다 (넘침={overflow:.1f}px).')
            print(f'진단: 표 행 높이 조절 - 행={index + 1}, 넘침={overflow:.1f}px', flush=True)
            _drag_table_boundary(frame, table, index, 0, 'height', overflow + 4)


def _close_table_sidebar(frame: Any) -> None:
    """Close the editor's optional side panel before it covers table menus."""
    sidebar = frame.locator('.se-sidebar:visible')
    if sidebar.count():
        panel = sidebar.first
        panel.locator('button.se-sidebar-close-button').click(timeout=TABLE_TIMEOUT_MS)
        panel.wait_for(state='hidden', timeout=TABLE_TIMEOUT_MS)
        print('진단: 표 메뉴를 가리는 오른쪽 편집 패널 닫음', flush=True)


def _normalized_cell_text(value: str) -> str:
    return value.replace('\u200b', '').replace('\u00a0', ' ').strip()


def _verify_table_cells(table: Any, expected: list[list[str]]) -> None:
    actual = table.locator(TABLE_ROWS_SELECTOR).evaluate_all(
        '(rows, selector) => rows.map(row => [...row.querySelectorAll(selector)].map(cell => cell.innerText))',
        TABLE_CELL_SELECTOR,
    )
    counts = [len(row) for row in actual]
    if len(actual) != len(expected) or any(count != len(expected[0]) for count in counts):
        raise EditorError(f'최종 행·열 불일치 (관측 행={len(actual)}, 행별 셀 개수={counts}).')
    for row, (expected_row, actual_row) in enumerate(zip(expected, actual), 1):
        for column, (value, observed) in enumerate(zip(expected_row, actual_row), 1):
            value, observed = _normalized_cell_text(value), _normalized_cell_text(observed)
            if observed != value:
                raise EditorError(f'최종 셀 내용 불일치 (행={row}, 열={column}, '
                                  f'예상={len(value)}자, 관측={len(observed)}자).')


def _focus_table_cell(cell: Any, page: Any, row: int, column: int) -> None:
    paragraph = cell.locator('.se-text-paragraph:visible').first
    target = paragraph if paragraph.count() else cell
    attempts = []
    for click in (target.click, target.dblclick):
        try:
            click(timeout=TABLE_TIMEOUT_MS, no_wait_after=True)
        except PlaywrightTimeoutError as exc:
            print(f'진단: 표 셀 클릭 시간 초과 - 행={row}, 열={column}, {_editor_error_detail(exc)}', flush=True)
        # SmartEditor may attach the text input asynchronously after a resize.
        deadline = monotonic() + 0.35
        while True:
            state = cell.evaluate('''cell => {
                const doc = cell.ownerDocument;
                const active = doc.activeElement;
                const selection = doc.getSelection();
                const anchor = selection?.anchorNode;
                const anchorElement = anchor?.nodeType === Node.ELEMENT_NODE ? anchor : anchor?.parentElement;
                const localCaret = !!anchor && selection.isCollapsed && cell.contains(anchor);
                const editable = !!anchorElement?.isContentEditable;
                const activeCell = !!active && cell.contains(active);
                if (activeCell && active.editContext) return 'edit-context';
                if (localCaret && editable && active?.isContentEditable && active.contains(anchor)) return 'caret';
                // SmartEditor displays the caret in the cell but sends keyboard input
                // through a shared iframe outside the table.
                const buffer = active?.tagName === 'IFRAME' && /^input_buffer[0-9]+$/.test(active.id);
                const bufferReady = !!buffer && !!active.contentDocument?.activeElement?.isContentEditable;
                const paragraph = anchorElement?.closest('.se-text-paragraph');
                if (localCaret && paragraph && cell.contains(paragraph) && bufferReady) return 'input-buffer';
                return `셀커서=${Number(localCaret)}, 편집가능=${Number(editable)}, 셀포커스=${Number(activeCell)}, 입력버퍼=${Number(bufferReady)}`;
            }''', timeout=TABLE_TIMEOUT_MS)
            if state in ('caret', 'edit-context', 'input-buffer'):
                return
            if monotonic() >= deadline:
                break
            page.wait_for_timeout(50)
        attempts.append(f'{click.__name__}({state})')
    print(f'진단: 표 셀 편집 위치 확인 실패 - 행={row}, 열={column}, ' + ' → '.join(attempts), flush=True)
    raise EditorError('입력 커서가 대상 셀의 편집 영역에 들어가지 않았습니다.')


def _insert_native_table(frame: Any, block: MarkdownTable) -> None:
    """Insert a native editor table, failing before draft save if it cannot be verified."""
    page = frame.owner.page
    tables = frame.locator(TABLE_COMPONENT_SELECTOR)
    table_number = 1
    stage = '기존 표 확인'
    target = (len(block.rows), len(block.rows[0]))
    started = monotonic()
    table = None
    completed_cells = 0
    try:
        table_count = tables.count()
        table_number = table_count + 1
        previous = tables.last.element_handle(timeout=TABLE_TIMEOUT_MS) if table_count else None
        print(f'진행 상황: 표 {table_number} 입력 시작 - {target[0]}행 {target[1]}열', flush=True)
        stage = '표 작업 공간 확보'
        _close_table_sidebar(frame)
        stage = '표 버튼 클릭'
        frame.locator(TABLE_BUTTON_SELECTOR + ':visible').first.click(timeout=TABLE_TIMEOUT_MS, no_wait_after=True)
        stage = '표 생성 확인'
        table = tables.nth(table_count)
        table.wait_for(state='visible', timeout=TABLE_TIMEOUT_MS)
        if previous is not None and not table.evaluate("""(candidate, previous) =>
            previous.isConnected && !!(previous.compareDocumentPosition(candidate) & Node.DOCUMENT_POSITION_FOLLOWING)
        """, previous, timeout=TABLE_TIMEOUT_MS):
            raise EditorError('새 표가 기존 마지막 표 뒤에 만들어졌는지 확인하지 못했습니다.')
        # Read the actual default size instead of assuming a fixed 3x3 table.
        stage = '초기 행·열 확인'
        deadline = monotonic() + TABLE_TIMEOUT_MS / 1000
        while True:
            try:
                initial = _table_shape(table)
                break
            except EditorError:
                if monotonic() >= deadline:
                    raise
                page.wait_for_timeout(200)
        print(f'진단: 표 {table_number} 초기 크기 - {initial[0]}행 {initial[1]}열', flush=True)
        stage = '행·열 조절'
        _resize_native_table(frame, table, target, page)
        stage = '열 너비 맞춤'
        if target[1] > 1:
            _equalize_table_columns(frame, table)
        stage = '셀 입력'
        rows = table.locator(TABLE_ROWS_SELECTOR)
        for row_index, values in enumerate(block.rows):
            cells = rows.nth(row_index).locator(TABLE_CELL_SELECTOR)
            for column_index, value in enumerate(values):
                stage = f'셀 입력 ({row_index + 1}행 {column_index + 1}열)'
                if value:
                    cell = cells.nth(column_index)
                    _focus_table_cell(cell, page, row_index + 1, column_index + 1)
                    page.keyboard.insert_text(value)
                    expected = _normalized_cell_text(value)
                    deadline = monotonic() + TABLE_TIMEOUT_MS / 1000
                    while True:
                        actual = _normalized_cell_text(cell.inner_text(timeout=TABLE_TIMEOUT_MS))
                        if actual == expected:
                            break
                        if monotonic() >= deadline:
                            raise EditorError(f'입력 직후 셀 내용 불일치 (예상={len(expected)}자, 관측={len(actual)}자).')
                        page.wait_for_timeout(200)
                completed_cells += 1
        stage = '내용별 열 너비 조절'
        _fit_table_columns(frame, table, block.rows)
        stage = '행 높이 확인'
        _fit_table_row_heights(frame, table)
        stage = '표 뒤 본문 이동'
        # Prefer the body block created after a table; otherwise request one by
        # clicking below the table before looking for it again.
        for attempt in range(25):
            is_after = table.evaluate("""table => {
                const sections = document.querySelectorAll('.se-section-text');
                const last = sections[sections.length - 1];
                return !!last && !!(table.compareDocumentPosition(last) & Node.DOCUMENT_POSITION_FOLLOWING);
            }""")
            if is_after:
                break
            if attempt == 0:
                bottom = frame.locator('button.se-canvas-bottom-button:visible')
                if bottom.count():
                    bottom.last.click(timeout=TABLE_TIMEOUT_MS)
                    continue
                table.scroll_into_view_if_needed(timeout=TABLE_TIMEOUT_MS)
                box = table.bounding_box()
                if box is None:
                    raise EditorError('표 뒤에 입력할 위치를 찾을 수 없습니다.')
                page.mouse.click(box['x'] + box['width'] / 2, box['y'] + box['height'] + 15)
            page.wait_for_timeout(200)
        else:
            raise EditorError('표 뒤의 본문 위치를 확인하지 못했습니다.')
        _current_text_section(frame).click(timeout=TABLE_TIMEOUT_MS)
        stage = '최종 셀 검증'
        _verify_table_cells(table, block.rows)
        print(f'진행 상황: 표 {table_number} 입력 완료 - {target[0]}행 {target[1]}열', flush=True)
    except (EditorError, PlaywrightError) as exc:
        elapsed = monotonic() - started
        print(f'진단: 표 {table_number} 실패 - 단계={stage}, 목표={target[0]}행 {target[1]}열, '
              f'처리한 셀={completed_cells}/{target[0] * target[1]}, 경과={elapsed:.2f}초, '
              f'{_editor_error_detail(exc)}', flush=True)
        if table is not None and not page.is_closed():
            try:
                rows, columns = _table_shape(table)
                print(f'진단: 실패 시 표 {table_number} 위치의 크기={rows}행 {columns}열', flush=True)
            except (EditorError, PlaywrightError) as state_error:
                print(f'진단: 실패 시 표 구조 조회 - {_editor_error_detail(state_error)}', flush=True)
        raise NativeTableError(f'표 {table_number} 작성 실패: {stage} ({target[0]}행 {target[1]}열). 작성 중인 탭을 확인하세요.') from exc


def _dismiss_optional_popups(frame: Any) -> None:
    """존재하는 경우에만 팝업/헬프패널을 닫는다 (F012). 없으면 조용히 넘어간다."""
    for selector in OPTIONAL_POPUP_SELECTORS:
        button = frame.locator(f"{selector}:visible").first
        if button.is_visible():
            try:
                button.click(timeout=POPUP_CHECK_TIMEOUT_MS)
            except PlaywrightTimeoutError:
                # A help panel can disappear while its close button is being resolved.
                continue


def _dismiss_draft_recovery_popup(frame: Any) -> None:
    """"작성 중인 글이 있습니다"(이전 임시저장 이어쓰기 확인) 팝업이 뜨면 "취소"를 눌러
    이전 글을 이어쓰지 않고 새 글쓰기를 그대로 진행한다(자동화가 이 팝업에서 멈추는
    문제, 실측 확인). 해시 클래스 대신 버튼 이름(텍스트/role)으로 찾는다 — 팝업이
    없으면 조용히 넘어간다.
    """
    button = frame.get_by_role("button", name="취소", exact=True)
    if button.count() == 1 and button.is_visible():
        button.click(timeout=POPUP_CHECK_TIMEOUT_MS)


def open_editor(page: Any, blog_id: str) -> Any:
    """Open and verify a blank editor before entering any draft content."""
    write_url = (WRITE_URL_TEMPLATE.format(blog_id=blog_id) if blog_id
                 else "https://blog.naver.com/MyBlog.naver?Redirect=Write&")

    def clear_popups(frame):
        _dismiss_draft_recovery_popup(frame)
        _dismiss_optional_popups(frame)

    for attempt in range(1, EDITOR_OPEN_MAX_ATTEMPTS + 1):
        progress = f"{attempt}/{EDITOR_OPEN_MAX_ATTEMPTS}"
        print(f"진단: 글쓰기 화면 열기 - 시도={progress}", flush=True)
        stage = "글쓰기 페이지 이동"
        try:
            page.goto(write_url)
            if not blog_id:
                # Naver resolves MyBlog.naver to the signed-in user's blog.
                parsed = urlparse(page.url)
                if parsed.scheme != "https" or parsed.hostname != "blog.naver.com":
                    raise EditorError("로그인한 사용자의 블로그를 확인하지 못했습니다.")

            stage = "글쓰기 프레임 표시 대기"
            page.wait_for_selector("#mainFrame", timeout=DEFAULT_TIMEOUT_MS)
            frame = page.frame_locator("#mainFrame")

            stage = "초기 팝업 확인"
            clear_popups(frame)
            stage = "제목 영역 조작 대기"
            title = frame.locator(TITLE_SECTION_SELECTOR)
            try:
                title.click(trial=True, timeout=POPUP_CHECK_TIMEOUT_MS)
            except PlaywrightTimeoutError:
                # The editor can show its recovery or help popup after the iframe loads.
                stage = "지연 팝업 확인"
                clear_popups(frame)
                stage = "제목 영역 조작 대기"
                title.click(trial=True, timeout=EDITOR_CONTROL_TIMEOUT_MS)

            stage = "본문 영역 표시 대기"
            frame.locator(".se-section-text:visible").first.wait_for(
                state="visible", timeout=EDITOR_CONTROL_TIMEOUT_MS,
            )
        except PlaywrightError as exc:
            print(f"진단: 에디터 준비 실패 - 시도={progress}, 단계={stage}, "
                  f"{_editor_error_detail(exc)}", flush=True)
            if (isinstance(exc, PlaywrightTimeoutError)
                    and attempt < EDITOR_OPEN_MAX_ATTEMPTS and not page.is_closed()):
                continue
            raise EditorError(f"글쓰기 에디터가 준비되지 않았습니다 ({stage}, 시도 {progress}).") from exc

        print(f"진단: 에디터 준비 완료 - 시도={progress}", flush=True)
        return frame


def input_title(frame: Any, title: str) -> None:
    """제목을 입력하고 에디터에 반영된 내용을 확인한다 (F005)."""
    title_locator = frame.locator(TITLE_SECTION_SELECTOR)
    stage = "제목 영역 클릭"
    try:
        title_locator.click(timeout=EDITOR_CONTROL_TIMEOUT_MS)
        stage = "제목 타이핑"
        title_locator.type(title, delay=TYPE_DELAY_MS, timeout=EDITOR_CONTROL_TIMEOUT_MS)
        stage = "제목 반영 확인"
        actual = title_locator.inner_text(timeout=EDITOR_CONTROL_TIMEOUT_MS)
        if " ".join(actual.split()) != " ".join(title.split()):
            raise EditorError("제목 영역에 입력한 내용이 요청한 제목과 일치하지 않습니다.")
    except (PlaywrightError, EditorError) as exc:
        print(f"진단: 제목 세부 동작 실패 - 단계={stage}, {_editor_error_detail(exc)}", flush=True)
        raise EditorError(f"제목 입력을 완료하지 못했습니다 ({stage}).") from exc


@contextmanager
def _body_step(operation: str, *, started: float | None = None, timeout_error=EditorError):
    if started is None:
        started = monotonic()
    print(f'진단: 본문 세부 단계 시작 - 단계={operation}', flush=True)
    try:
        yield
    except PlaywrightTimeoutError as exc:
        print(f'진단: 본문 세부 단계 실패 - 단계={operation}, 경과={monotonic() - started:.2f}초, '
              f'{_editor_error_detail(exc)}', flush=True)
        raise timeout_error(f'본문 입력 시간 초과 ({operation})') from exc


@contextmanager
def guard_editor_paste(frame: Any):
    """자동 입력 중 이 편집기에서만 외부 붙여넣기와 클립보드 조회를 막는다."""
    document = frame.locator('html')
    document.evaluate('''root => {
        const view = root.ownerDocument.defaultView;
        const clipboard = view.navigator.clipboard;
        const restore = [];
        const block = event => {
            if (event.type === 'keydown' && !(
                ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'v')
                || (event.shiftKey && event.key === 'Insert')
            )) return;
            if (event.type === 'beforeinput' && !['insertFromPaste', 'insertFromPasteAsQuotation',
                'insertFromDrop'].includes(event.inputType)) return;
            event.preventDefault();
            event.stopImmediatePropagation();
        };
        const events = ['keydown', 'beforeinput', 'paste', 'drop'];
        // A link dialog can read the clipboard without dispatching a paste event.
        try {
            for (const name of ['readText', 'read']) {
                if (!clipboard || typeof clipboard[name] !== 'function') continue;
                const original = Object.getOwnPropertyDescriptor(clipboard, name);
                const empty = async () => name === 'readText' ? '' : [];
                Object.defineProperty(clipboard, name, {configurable: true, value: empty});
                restore.push(() => {
                    if (clipboard[name] !== empty) return;
                    if (original) Object.defineProperty(clipboard, name, original);
                    else delete clipboard[name];
                });
            }
        } catch (error) {
            restore.forEach(undo => undo());
            throw error;
        }
        for (const type of events) view.addEventListener(type, block, true);
        view.removeDraftPasteGuard = () => {
            for (const type of events) view.removeEventListener(type, block, true);
            restore.forEach(undo => undo());
            delete view.removeDraftPasteGuard;
        };
    }''')
    try:
        yield
    finally:
        try:
            document.evaluate('root => root.ownerDocument.defaultView.removeDraftPasteGuard?.()',
                              timeout=POPUP_CHECK_TIMEOUT_MS)
        except PlaywrightError:
            print('진단: 작성 탭의 자동 입력 보호 해제를 확인하지 못했습니다.', flush=True)


def _attach_body_image(frame: Any, image_path: str, block: int, failures: dict[int, int]) -> bool:
    while failures.get(block, 0) < IMAGE_UPLOAD_ATTEMPTS:
        try:
            with _body_step(f'블록 {block} 이미지 업로드', timeout_error=ImageUploadTimeout):
                attached = upload_image(frame, image_path)
        except ImageUploadTimeout as exc:
            count = failures.get(block, 0) + 1
            failures[block] = count
            # A file already handed off can appear later, so abandon this tab before continuing.
            if isinstance(exc.__cause__, UploadConfirmationTimeout):
                raise
            if count < IMAGE_UPLOAD_ATTEMPTS:
                print(f'진단: 이미지 업로드 재시도 - 블록={block}, 재시도={count}/{IMAGE_UPLOAD_ATTEMPTS - 1}', flush=True)
            continue
        if attached:
            return True
        break
    print(f'진단: 이미지 첨부 생략 - 블록={block}', flush=True)
    return False


def input_body(frame: Any, parsed: ParsedMarkdown, base_dir: Path, *,
               image_failures: dict[int, int] | None = None) -> list[str]:
    """.se-section-text에 본문을 줄 단위 지연 타이핑한다 (F006).

    본문 줄이 로컬 이미지 참조 경로를 포함하면 image_uploader.upload_image를
    호출해 해당 위치에 실제 이미지를 삽입하고(대체 텍스트/마크다운 문법은 타이핑하지
    않음), "## "로 시작하는 소제목 줄은 접두어만 뗀 순수 텍스트로 그대로 입력한다.
    줄 안(문장 중간 포함)에 마크다운 링크(`[텍스트](url)`) 또는 마크다운 문법 없는
    단독 URL이 있으면 _split_line_by_links로 줄을 [링크 앞 문장]/[링크]/[링크 뒤
    문장] 문단으로 쪼갠다. 일반 링크는 제목과 카드로 표시한다. 각
    문단 처리 후 Enter로 줄바꿈한다. md의 문단 구분용 빈 줄은 타이핑하지
    않고 건너뛴다(그대로 타이핑하면 문장 사이마다 빈 문단이 하나 더 생겨 간격이
    두 배로 벌어진다). 대신 소제목(##) 줄 앞에는 Enter를 한 번 더 눌러 이전 문단과의
    간격을 의도적으로 한 줄 더 띄운다. 소제목 문단을 끝낸 직후에는
    HEADING_SAFETY_DELAY_MS만큼 대기한다(에디터가 새 문단을 안정시키기 전에 바로
    다음 줄을 타이핑하면 그 타이핑이 멈춰버리는 문제가 실측 확인됨).

    md 안의 이미지 경로는 "images/파일명"처럼 md 파일 자신을 기준으로 한 상대경로로
    적혀 있을 수 있다(사용자가 md를 직접 열어봐도 알아보기 쉽도록). 이 경로를 실제
    파일로 찾을 때는 프로세스의 현재 작업 디렉터리가 아니라 base_dir(=md 파일이 있는
    폴더, main.py가 --md 인자에서 계산해 넘겨줌) 기준으로 해석해야 한다 — 그래야
    main.py를 어느 디렉터리에서 실행하든 항상 올바른 파일을 찾는다.

    일반 본문의 강조는 입력 시 처리하고 링크 카드만 입력 후 역순으로 적용한다.

    소제목(인용구)은 이 방식을 쓸 수 없다 — 실측 확인 결과 네이버 에디터의
    "인용구"는 글자크기/굵게처럼 이미 입력된 문단에 커서만 두고 적용하는 문단
    서식이 아니라, 이미지/코드블록처럼 별도 컴포넌트를 삽입하는 기능이다. 그래서
    타이핑이 끝난 뒤 되돌아가 서식을 적용하면 텍스트는 그대로 일반 글자로 남고
    빈 인용구 블록만 새로 생긴다. 따라서 소제목은 순서를 반대로 해서, 먼저
    _apply_quotation_line로 인용구(버티컬 라인) 블록을 연 뒤 그 안에 텍스트를
    타이핑한다. 서식 적용 직후 곧바로 타이핑하면 에디터가 인용구 컴포넌트를 아직
    완전히 생성하지 못한 상태라 글자가 일부 누락되는 현상이 있어(사용자 보고),
    타이핑 전에 HEADING_FORMAT_APPLY_DELAY_MS만큼 대기한다.

    .se-section-text locator를 한 번만 잡아 루프 내내 재사용하지 않고 매번
    _current_text_section(frame)으로 새로 조회한다 — 이미지를 삽입하면 네이버
    에디터가 그 아래에 새 .se-section-text 블록을 추가해 문서 안에 이 클래스를 가진
    요소가 2개 이상 존재하게 되고, 캐시해둔 locator로 이후 type()/press()를 호출하면
    "strict mode violation: resolved to 2 elements"로 죽는다(실측 확인).
    """
    with _body_step('본문 입력 영역 클릭'):
        _current_text_section(frame).click()

    local_image_paths = {img.path for img in parsed.images if img.is_local}
    if image_failures is None:
        image_failures = {}

    # running_text는 DOM 검색과 같은 순서로 일반 본문 문단만 기록한다.
    link_requests: list[tuple[int, str, str, bool]] = []
    seen_link_urls = set()
    emphasized: set[str] = set()
    verified = 0
    running_text = ""

    body_lines = deduplicate_source_links("\n".join(parsed.body_lines)).splitlines()
    affiliate_draft = any(_AFFILIATE_DISCLOSURE.search(line) for line in body_lines)
    for block_number, block in enumerate(split_body_blocks(body_lines), start=1):
        if isinstance(block, MarkdownTable):
            with _body_step(f'블록 {block_number} 표 삽입'):
                _insert_native_table(frame, block)
            continue
        line = block
        stripped = line.strip()
        if stripped == "":
            continue
        matched_path = None
        if local_image_paths and "![" in line:
            matched_path = next(
                (img.path for img in extract_markdown_images(line)
                 if img.is_local and img.path in local_image_paths),
                None,
            )
        if matched_path:
            candidate = Path(matched_path)
            resolved_path = str(candidate if candidate.is_absolute() else (base_dir / candidate).resolve())
            if not _attach_body_image(frame, resolved_path, block_number, image_failures):
                continue
            with _body_step(f'블록 {block_number} 이미지 뒤 줄바꿈'):
                _current_text_section(frame).press("Enter")
        elif line.startswith(HEADING_PREFIX):
            heading_text = HIGHLIGHT_MARKER_PATTERN.sub(r"\1", line[len(HEADING_PREFIX) :])
            # 소제목에 마크다운 링크가 섞여 있어도(정상적인 사용은 아니지만) 대괄호/
            # URL 문법이 그대로 노출되지 않도록 앵커 텍스트만 남긴다. 소제목은 링크
            # 서식(밑줄 등)까지는 적용하지 않는다 — 인용구 컴포넌트라 링크가
            # 훑는 .se-section-text 검색 대상이 아니라 지연 적용 방식 자체를 쓸 수 없다.
            heading_text = INLINE_MD_LINK_FULL_PATTERN.sub(r"\1", heading_text)
            with _body_step(f'블록 {block_number} 소제목 앞 줄바꿈'):
                _current_text_section(frame).press("Enter")
            if not _apply_quotation_line(frame, block_number):
                with _body_step(f'블록 {block_number} 소제목 일반 텍스트 입력'):
                    section = _current_text_section(frame)
                    section.type(heading_text, delay=TYPE_DELAY_MS)
                    section.press("Enter")
                running_text += heading_text + '\n'
                continue
            frame.owner.page.wait_for_timeout(HEADING_FORMAT_APPLY_DELAY_MS)
            with _body_step(f'블록 {block_number} 소제목 입력'):
                _current_text_section(frame).type(heading_text, delay=TYPE_DELAY_MS)
            with _body_step(f'블록 {block_number} 소제목 인용구 종료'):
                _exit_quotation_block(frame)
                frame.owner.page.wait_for_timeout(HEADING_SAFETY_DELAY_MS)
        else:
            # 링크가 있으면 이 줄은 여러 문단(링크 앞 문장/링크 카드/링크 뒤 문장)으로
            # 쪼개진다 — 링크가 없으면 세그먼트 1개(전체 줄)뿐이라 기존과 동일하게
            # 동작한다. 세그먼트마다 Enter를 직접 눌러 문단을 나누므로, 루프 끝의
            # 공통 Enter는 건너뛴다(continue).
            # 링크 전체를 감싼 마커는 URL 분리 전에 제거한다.
            line = HIGHLIGHT_MARKER_PATTERN.sub(
                lambda m: m[1] if _LINE_LINK_PATTERN.search(m[1]) or stripped.startswith(("#", "![")) else m[0],
                line,
            )
            line = re.sub(r'^\s*[-*+]\s+(?=\[[^\]]+\]\(https?://|https?://)', '', line)
            segments = _split_line_by_links(line)
            for segment in segments:
                if segment[0] == "text":
                    content = segment[1]
                    if content.strip() == "":
                        continue
                    with _body_step(f'블록 {block_number} 문단 입력'):
                        clean_text, successes = _type_emphasis_runs(frame, content, emphasized)
                        verified += successes
                        running_text += clean_text
                else:
                    _, anchor, url = segment
                    url_key = source_link_key(url)
                    link_text = anchor
                    with _body_step(f'블록 {block_number} 링크 문구 입력'):
                        _current_text_section(frame).type(anchor, delay=TYPE_DELAY_MS)
                        # OG insertion replaces its paragraph. Keep the source title above it.
                        if url_key not in seen_link_urls:
                            _current_text_section(frame).press("Enter")
                            running_text += anchor + "\n"
                            anchor = "바로가기"
                            _current_text_section(frame).type(anchor, delay=TYPE_DELAY_MS)
                    if url_key not in seen_link_urls:
                        required = (affiliate_draft or _link_url_key(url).partition("://")[2].partition("/")[0] in _AFFILIATE_DOMAINS
                                    or "제휴 링크" in segment[1])
                        occurrence = _count_prior_occurrences(running_text, anchor, len(running_text))
                        link_requests.append((occurrence, url, link_text, required))
                        seen_link_urls.add(url_key)
                    running_text += anchor
                with _body_step(f'블록 {block_number} 문단 줄바꿈'):
                    _current_text_section(frame).press("Enter")
                running_text += "\n"

    print(f"진단: 핵심어 강조 검증 {verified}/{len(emphasized)}건", flush=True)
    # 링크 카드 변환은 뒤부터 진행해 앞에 남은 링크 문구의 순번을 보존한다.
    inserted_urls = []
    removed_links = 0
    for link_number in range(len(link_requests), 0, -1):
        occurrence, url, link_text, required = link_requests[link_number - 1]
        result = _apply_link(frame, "바로가기", occurrence, url, link_number=link_number)
        if result is True:
            inserted_urls.append(url)
            continue
        if result is False or required:
            raise LinkInsertionError(link_number, required=required)
        if not _remove_failed_link(frame, occurrence, link_text, link_number=link_number):
            print(f"경고: 링크 {link_number}번 문구가 남아 있을 수 있습니다. 작성을 계속합니다.", flush=True)
            continue
        removed_links += 1
    if removed_links:
        print(f"진단: 실패한 링크와 문구 제외 - {removed_links}건", flush=True)
    return inserted_urls


def _fallback_link_label(url: str) -> str:
    """앵커 텍스트가 없는 단독 URL에 쓸 표시용 라벨을 만든다.

    도메인 파싱이 실패할 때만 LINK_PLACEHOLDER를 사용한다.
    """
    parts = urlparse(url)
    domain = parts.hostname
    if not domain:
        return LINK_PLACEHOLDER
    name = unquote(parts.path.rstrip('/').split('/')[-1])
    name = re.sub(r'\.(pdf|html?|php|aspx?)$', '', name, flags=re.I)
    name = ' '.join(name.replace('_', ' ').split())[:70]
    return f'{domain} · {name}' if name else domain


def _split_line_by_links(line: str) -> list[tuple[str, str] | tuple[str, str, str]]:
    """줄을 링크 앞뒤 일반 텍스트와 링크로 분리한다.

    각 항목은 ("text", 문단으로 타이핑할 내용) 또는 ("link", 앵커_텍스트, url)
    튜플이다. 링크가 하나도 없으면 [("text", line)] 하나만 돌려준다(기존 동작과
    동일). 마크다운 링크(`[텍스트](url)`)는 그 앵커 텍스트를 그대로 쓰고, 앵커
    텍스트가 없는 단독 URL은 _fallback_link_label로 도메인 기반 라벨을 만든다.
    단독 URL 뒤에 흔히 붙는 문장부호(_TRAILING_URL_PUNCTUATION)는
    URL에서 제외하고 뒤 문장에 그대로 남긴다.
    """
    segments: list[tuple[str, str] | tuple[str, str, str]] = []
    pos = 0
    for match in _LINE_LINK_PATTERN.finditer(line):
        raw = match.group(0)
        start, end = match.start(), match.end()
        md_match = INLINE_MD_LINK_FULL_PATTERN.fullmatch(raw)
        if md_match:
            anchor, url = HIGHLIGHT_MARKER_PATTERN.sub(r"\1", md_match.group(1)), md_match.group(2)
        else:
            trimmed = raw.rstrip(_TRAILING_URL_PUNCTUATION)
            if not trimmed:
                continue
            end = start + len(trimmed)
            url = trimmed
            anchor = _fallback_link_label(url)

        if anchor.strip() in ('출처', '링크', '바로가기', '여기', '원문', 'PDF') or anchor == url:
            anchor = _fallback_link_label(url)
        before = line[pos:start]
        if before:
            segments.append(("text", before))
        segments.append(("link", anchor, url))
        pos = end

    tail = line[pos:]
    if tail:
        segments.append(("text", tail))
    if not segments:
        segments.append(("text", ""))
    return segments


def _count_prior_occurrences(text: str, phrase: str, start: int) -> int:
    # 검색 범위에 대상 시작 이후의 일부를 포함해 겹쳐 시작하는 일치도 센다.
    preceding = text[:start + len(phrase) - 1]
    return sum(1 for _ in re.finditer(rf"(?={re.escape(phrase)})", preceding))


def _find_text_occurrence(frame: Any, phrase: str, occurrence_index: int, *, scroll: bool = False) -> dict | None:
    return frame.locator("body").evaluate(
        f"(el, args) => ({_FIND_TEXT_OCCURRENCE_JS})(...args)",
        [phrase, occurrence_index, scroll],
    )


def _select_text_occurrence(frame: Any, phrase: str, occurrence_index: int) -> bool:
    """.se-section-text 안에서 phrase의 occurrence_index번째(0-based) 등장 위치를
    실제 마우스 드래그로 선택한다. 성공하면 True, 대상을 못 찾으면 False.

    링크 카드 전용이다.
    """
    rect = _find_text_occurrence(frame, phrase, occurrence_index, scroll=True)
    if rect is None:
        return False
    return _drag_text_range(frame, rect)


def _drag_text_range(frame: Any, rect: dict) -> bool:
    iframe = frame.owner
    page = iframe.page
    mainframe_box = iframe.bounding_box()
    if mainframe_box is None:
        return False

    # Range 좌표의 원점은 iframe 테두리 안쪽이다.
    border_x, border_y = iframe.evaluate("iframe => [iframe.clientLeft, iframe.clientTop]")
    origin_x = mainframe_box["x"] + border_x
    origin_y = mainframe_box["y"] + border_y
    start_x = origin_x + rect["startX"]
    start_y = origin_y + rect["startY"]
    end_x = origin_x + rect["endX"]
    end_y = origin_y + rect["endY"]
    page.mouse.move(start_x, start_y)
    page.mouse.down()
    page.mouse.move(end_x, end_y, steps=6)
    page.mouse.up()
    return True


_LINK_CLEANUP_PARAGRAPHS_JS = r"""
    const normalize = text => text.replaceAll('\u00a0', ' ').replace(/[\u200b\ufeff]/g, '');
    const paragraphs = Array.from(document.querySelectorAll('.se-section-text .se-text-paragraph'))
        .filter(paragraph => paragraph.getClientRects().length > 0);
    const texts = paragraphs.map(paragraph => normalize(paragraph.textContent));
"""

_LINK_CLEANUP_TARGET_JS = "(body, [occurrence, linkText, verifySelection]) => {" + _LINK_CLEANUP_PARAGRAPHS_JS + r"""
    const label = '바로가기';
    let count = 0;
    const end = texts.findIndex(text => {
        for (let start = text.indexOf(label); start !== -1; start = text.indexOf(label, start + 1)) {
            if (count++ === occurrence) return true;
        }
        return false;
    });
    if (end < 1 || texts[end] !== label) return null;
    const start = end - 1;
    const first = paragraphs[start];
    const last = paragraphs[end];
    if (texts[start] !== normalize(linkText) || first.nextElementSibling !== last) return null;

    const expected = texts.filter((text, index) => (index < start || index > end) && text.trim());
    const range = document.createRange();
    range.setStart(first, 0);
    range.setEnd(last, last.childNodes.length);
    if (verifySelection === 'select' && first.isContentEditable && last.isContentEditable) {
        let host = first;
        while (host.parentElement?.isContentEditable) host = host.parentElement;
        if (!host.contains(last)) return null;
        host.focus();
        document.getSelection().removeAllRanges();
        document.getSelection().addRange(range);
    }
    if (verifySelection) {
        const selection = document.getSelection();
        if (!selection || selection.rangeCount !== 1 || selection.isCollapsed) return null;
        const selected = selection.getRangeAt(0);
        if (!first.contains(selected.startContainer) || !last.contains(selected.endContainer)) return null;
        const prefix = range.cloneRange();
        prefix.setEnd(selected.startContainer, selected.startOffset);
        const suffix = range.cloneRange();
        suffix.setStart(selected.endContainer, selected.endOffset);
        if (normalize(prefix.toString()) || normalize(suffix.toString())) return null;

        // SmartEditor may route keyboard input through its shared input iframe.
        const active = document.activeElement;
        const editorFocused = active?.isContentEditable && active.contains(first) && active.contains(last);
        const bufferFocused = active?.tagName === 'IFRAME' && /^input_buffer[0-9]+$/.test(active.id)
            && active.contentDocument?.activeElement?.isContentEditable;
        return editorFocused || bufferFocused ? expected : null;
    }

    first.scrollIntoView({behavior: 'instant', block: 'center', inline: 'nearest'});
    const textRects = paragraph => {
        const textRange = document.createRange();
        textRange.selectNodeContents(paragraph);
        return Array.from(textRange.getClientRects()).filter(rect => rect.width > 0);
    };
    const from = textRects(first)[0];
    const to = textRects(last).at(-1);
    return from && to ? {
        expected, startX: from.left, startY: from.top + from.height / 2,
        endX: to.right, endY: to.top + to.height / 2
    } : null;
}"""


def _remove_failed_link(frame: Any, occurrence: int, link_text: str, *, link_number: int) -> bool:
    """Verify the link text and shortcut before sending a single native deletion."""
    stage = '삭제 대상 식별'
    body = frame.locator("body")
    try:
        target = body.evaluate(_LINK_CLEANUP_TARGET_JS, [occurrence, link_text, False])
        if target is None:
            raise EditorError('링크 문구와 바로가기의 위치를 확인하지 못했습니다.')
        stage = '문단 선택 확인'
        if (not _drag_text_range(frame, target)
                or body.evaluate(_LINK_CLEANUP_TARGET_JS, [occurrence, link_text, True]) != target["expected"]):
            # 문단 경계에서 드래그가 빗나가면 글자 안쪽에서 다시 선택한다.
            retry = body.evaluate(_LINK_CLEANUP_TARGET_JS, [occurrence, link_text, False])
            if not retry or retry["expected"] != target["expected"]:
                raise EditorError('삭제 대상이 변경되었습니다.')
            retry["startX"] += 2
            retry["endX"] -= 2
            _drag_text_range(frame, retry)
            if (body.evaluate(_LINK_CLEANUP_TARGET_JS, [occurrence, link_text, True]) != target["expected"]
                    and body.evaluate(_LINK_CLEANUP_TARGET_JS, [occurrence, link_text, "select"]) != target["expected"]):
                raise EditorError('삭제할 문단 전체가 선택됐는지 확인하지 못했습니다.')
        stage = '삭제 키 입력'
        page = frame.owner.page
        page.keyboard.press("Backspace")
        stage = '삭제 결과 확인'
        deadline = monotonic() + 0.5
        while True:
            actual = body.evaluate("() => {" + _LINK_CLEANUP_PARAGRAPHS_JS
                                   + "return texts.filter(text => text.trim());}")
            if actual == target["expected"]:
                break
            if monotonic() >= deadline:
                raise EditorError('삭제 후 나머지 문단의 내용을 확인하지 못했습니다.')
            page.wait_for_timeout(50)
    except (EditorError, PlaywrightError) as exc:
        print(f'진단: 링크 문단 정리 실패 - 번호={link_number}, 단계={stage}, '
              f'{_editor_error_detail(exc)}', flush=True)
        return False
    print(f'진단: 링크 문단 정리 완료 - 번호={link_number}', flush=True)
    return True


def _pink_font_swatch(swatches: Any) -> tuple[str, str]:
    """기본 색에 가장 가까운 읽기 쉬운 분홍색을 네이버 팔레트에서 고른다."""
    swatches.first.wait_for(state="visible", timeout=HIGHLIGHT_TIMEOUT_MS)
    palette = swatches.evaluate_all(
        '(buttons) => buttons.map(button => [button.getAttribute("data-color"), button.title])'
    )
    preferred = tuple(bytes.fromhex(HIGHLIGHT_COLOR_HEX[1:]))
    choices = []
    for attributes in palette:
        for color in attributes:
            if not color or not re.fullmatch(r"#[\da-fA-F]{6}", color):
                continue
            rgb = tuple(bytes.fromhex(color[1:]))
            red, green, blue = rgb
            if red < blue + 35 or blue < green + 10:
                continue
            linear = [(channel / 255 + 0.055) / 1.055 for channel in rgb]
            linear = [((value ** 2.4) if channel > 10 else channel / 3294.6)
                      for value, channel in zip(linear, rgb)]
            luminance = sum(value * weight for value, weight in zip(linear, (0.2126, 0.7152, 0.0722)))
            if luminance <= 1.05 / 4.5 - 0.05:
                distance = sum((channel - target) ** 2 for channel, target in zip(rgb, preferred))
                choices.append((distance, color, f"rgb({red}, {green}, {blue})"))
    if not choices:
        raise EditorError("분홍색 글자색 스와치를 찾지 못했습니다.")
    _, color, css_color = min(choices)
    return color, css_color


def _emphasis_runs(text: str, seen: set[str]):
    """Yield plain text and numbered emphasis runs, keeping every input character except markers."""
    pos = 0
    for match in HIGHLIGHT_MARKER_PATTERN.finditer(text):
        phrase = match[1]
        key = re.sub(r"\s+", "", unicodedata.normalize("NFKC", phrase)).casefold()
        label = key.strip("[]【】:-·：")
        if (not label or key in seen or len(seen) >= HIGHLIGHT_MAX_COUNT
                or label in {"출처", "참고", "참고자료", "자료출처", "참고링크", "관련링크", "원문", "출처및참고자료"}
                or re.search(r"[#\n]|[.!?。！？](?:\s|$)", phrase.strip())
                or text[:match.start()].endswith("#")):
            continue
        if match.start() > pos:
            yield HIGHLIGHT_MARKER_PATTERN.sub(r"\1", text[pos:match.start()]), 0
        seen.add(key)
        yield phrase, len(seen)
        pos = match.end()
    if pos < len(text):
        yield HIGHLIGHT_MARKER_PATTERN.sub(r"\1", text[pos:]), 0


def _tail_style(frame: Any, suffix: str = "") -> dict:
    """Read the final paragraph only. No selection, scrolling or DOM edits."""
    return _current_text_section(frame).evaluate(r"""(section, suffix) => {
        const p = Array.from(section.querySelectorAll('.se-text-paragraph')).pop() || section;
        const walker = document.createTreeWalker(p, NodeFilter.SHOW_TEXT);
        const parts = [];
        let text = '', n;
        const clean = value => value.replace(/\u00a0/g, ' ').replace(/[\u200b\ufeff]/g, '');
        while ((n = walker.nextNode())) {
            if (n.parentElement.closest('.se-placeholder')) continue;
            const value = clean(n.data);
            text += value;
            if (value.trim()) parts.push([text.length, n.parentElement]);
        }
        const start = text.length - clean(suffix).length;
        const nodes = suffix ? parts.filter(([end]) => end > start).map(([, el]) => el)
                             : [parts.at(-1)?.[1] || p.querySelector('span') || p];
        const styles = nodes.map(el => getComputedStyle(el));
        const colors = [...new Set(styles.map(s => s.color))];
        const bold = [...new Set(styles.map(s => Number(s.fontWeight) >= 600))];
        return {matches: text.endsWith(clean(suffix)), color: colors.length === 1 ? colors[0] : null,
                bold: bold.length === 1 ? bold[0] : null};
    }""", suffix)


def _color_option(frame: Any, color: str) -> Any:
    return frame.locator(
        f'.se-color-palette:is([data-color="{color}" i], [title="{color}" i]):visible'
    ).first


def _open_font_palette(frame: Any, button: Any, swatches: Any) -> None:
    """A slow toolbar click may have opened the palette even when the call timed out."""
    for attempt in range(2):
        if swatches.first.is_visible():
            return
        try:
            timeout = EDITOR_CONTROL_TIMEOUT_MS if attempt else HIGHLIGHT_TIMEOUT_MS
            button.click(timeout=timeout)
            swatches.first.wait_for(state="visible", timeout=timeout)
            return
        except PlaywrightTimeoutError as exc:
            if swatches.first.is_visible():
                return
            if attempt:
                raise
            print(f"진단: 글자색 도구 다시 확인 - {_editor_error_detail(exc)}", flush=True)
            _dismiss_optional_popups(frame)


def _type_emphasis(frame: Any, phrase: str, number: int, base: dict) -> bool:
    """Only fall back before typing. Never retry a potentially partial text insertion."""
    page = frame.owner.page
    button = frame.locator(FONT_COLOR_BUTTON_SELECTOR).first
    swatches = frame.locator(FONT_COLOR_SWATCH_SELECTOR)
    stage = "글자색 도구 열기"
    try:
        _open_font_palette(frame, button, swatches)
        stage = "복원 색상 확인"
        rgb = re.fullmatch(r"rgb\((\d+), (\d+), (\d+)\)", base["color"] or "")
        if not rgb:
            raise EditorError("원래 글자색을 확인하지 못했습니다.")
        original = "#" + bytes(map(int, rgb.groups())).hex()
        if frame.locator(".se-color-palette-no-color.se-is-selected:visible").first.is_visible():
            original = ""
        _color_option(frame, original).wait_for(state="visible", timeout=HIGHLIGHT_TIMEOUT_MS)
        stage = "강조 색상 확인"
        color, css_color = _pink_font_swatch(swatches)
    except (PlaywrightError, EditorError) as exc:
        if swatches.first.is_visible():
            page.keyboard.press("Escape")
            swatches.first.wait_for(state="hidden", timeout=HIGHLIGHT_TIMEOUT_MS)
        print(f"진단: 강조 미적용 또는 결과 불명 - 번호={number}, 단계={stage}, "
              f"{_editor_error_detail(exc)}", flush=True)
        _current_text_section(frame).type(phrase, delay=BODY_TEXT_TYPE_DELAY_MS)
        return False

    toggled = False
    try:
        _color_option(frame, color).click(timeout=EDITOR_CONTROL_TIMEOUT_MS)
        swatches.first.wait_for(state="hidden", timeout=EDITOR_CONTROL_TIMEOUT_MS)
        if not base["bold"]:
            page.keyboard.press("Control+b")
            toggled = True
        _current_text_section(frame).type(phrase, delay=BODY_TEXT_TYPE_DELAY_MS)
    finally:
        # Never continue the draft with a potentially active emphasis mode.
        try:
            if toggled:
                page.keyboard.press("Control+b")
        finally:
            _open_font_palette(frame, button, swatches)
            _color_option(frame, original).click(timeout=EDITOR_CONTROL_TIMEOUT_MS)
            swatches.first.wait_for(state="hidden", timeout=EDITOR_CONTROL_TIMEOUT_MS)
    status = _tail_style(frame, phrase)
    if not status["matches"]:
        raise EditorError("강조 문구의 입력 결과가 일치하지 않습니다.")
    if status["color"] != css_color or not status["bold"]:
        print(f"진단: 강조 미적용 또는 결과 불명 - 번호={number}, 단계=굵기와 글자색 확인, "
              f"실제={status}", flush=True)
        return False
    return True


def _type_emphasis_runs(frame: Any, text: str, seen: set[str]) -> tuple[str, int]:
    clean = []
    successes = 0
    base = None
    for part, number in _emphasis_runs(text, seen):
        clean.append(part)
        if number:
            if base is None:
                base = _tail_style(frame)
            successes += _type_emphasis(frame, part, number, base)
        else:
            _current_text_section(frame).type(part, delay=BODY_TEXT_TYPE_DELAY_MS)
            if base and part.strip() and _tail_style(frame, part) != base:
                raise EditorError("강조 뒤 일반 문구의 내용 또는 서식 복원을 확인하지 못했습니다.")
    return "".join(clean), successes


def _current_text_section(frame: Any) -> Any:
    """현재 타이핑 대상인 .se-section-text를 매번 새로 조회해서 반환한다.

    이미지 삽입 등으로 .se-section-text가 여러 개 생겼을 때 항상 가장 마지막(최신,
    보통 커서가 가 있는) 섹션을 골라야 하므로 .last를 쓴다.
    """
    return frame.locator(".se-section-text").last


def _apply_quotation_line(frame: Any, block_number: int) -> bool:
    """인용구 삽입을 확인한다. 메뉴를 열 수 없으면 일반 소제목 입력으로 전환한다."""
    prefix = f'블록 {block_number} 소제목 인용구'
    trigger = frame.locator(QUOTATION_TRIGGER_SELECTOR + ':visible').first
    option = frame.locator(QUOTATION_LINE_OPTION_SELECTOR + ':visible')
    timeout = SUBHEADING_STYLE_TIMEOUT_MS
    # 클릭 후 네이버 SPA의 탐색 이벤트를 기다리다가 시간 초과된 전례가 있다.
    click_options = {'timeout': timeout, 'no_wait_after': True}
    for attempt in range(2):
        stage = '메뉴 열기'
        started = monotonic()
        try:
            if not option.is_visible():
                trigger.click(**click_options)
            stage = '옵션 조작 가능 대기'
            started = monotonic()
            option.click(trial=True, **click_options)
            break
        except PlaywrightTimeoutError as exc:
            if attempt == 1:
                if stage == '메뉴 열기' and not option.is_visible():
                    print(f'진단: {prefix} 메뉴를 열지 못해 일반 텍스트로 입력합니다.', flush=True)
                    return False
                with _body_step(f'{prefix} {stage}', started=started):
                    raise
            print(f'진단: {prefix} 재시도 - 단계={stage}, {_editor_error_detail(exc)}', flush=True)

    quotations = frame.locator(QUOTATION_COMPONENT_SELECTOR)
    new_quotation = quotations.nth(quotations.count())
    with _body_step(f'{prefix} 옵션 클릭'):
        try:
            option.click(**click_options)
        except PlaywrightTimeoutError as click_error:
            # 클릭이 이미 전달됐을 수 있으므로 컴포넌트만 확인한다.
            try:
                new_quotation.wait_for(state='visible', timeout=timeout)
            except PlaywrightTimeoutError:
                raise click_error from None
            return True
    with _body_step(f'{prefix} 삽입 확인'):
        new_quotation.wait_for(state='visible', timeout=timeout)
    return True


def _exit_quotation_block(frame: Any) -> None:
    """방금 텍스트를 입력한 인용구 컴포넌트를 벗어나 일반 문단으로 돌아간다.

    인용구 컴포넌트의 bounding box 바로 아래(마진 QUOTATION_EXIT_CLICK_MARGIN_PX)의
    빈 영역을 마우스로 클릭한다 — 라이브 디버깅으로 확인한 유일하게 동작하는 방법
    (Enter 키로는 컴포넌트를 못 벗어난다). 클릭한 지점에 새 "본문" 문단이 생기고,
    이후 타이핑하는 텍스트는 인용구 서식을 물려받지 않는다.
    """
    box = frame.locator(QUOTATION_COMPONENT_SELECTOR).last.bounding_box()
    if box is None:
        return
    x = box["x"] + box["width"] / 2
    y = box["y"] + box["height"] + QUOTATION_EXIT_CLICK_MARGIN_PX
    frame.owner.page.mouse.click(x, y)


def _card_reference(number: int, key: str) -> str:
    # 같은 도메인의 링크도 구분하되 경로와 쿼리 값은 로그에 남기지 않는다.
    try:
        host = urlparse(key).hostname or '확인 불가'
    except ValueError:
        host = '확인 불가'
    return f'{number}번({host}, 식별값={sha256(key.encode()).hexdigest()[:10]})'


def verify_link_cards(frame: Any, inserted_urls: list[str], *, draft: bool = False) -> None:
    action = '임시저장' if draft else '발행'
    destinations = frame.locator(LINK_CARD_SELECTOR).evaluate_all('''cards => cards.map(card => {
        const isWebUrl = url => typeof url === 'string'
            && (url.startsWith('https://') || url.startsWith('http://'));
        const anchors = Array.from(card.querySelectorAll('a[href]'))
            .filter(anchor => {
                const href = anchor.getAttribute('href').trim();
                return isWebUrl(href) || href.startsWith('//');
            })
            .map(anchor => anchor.href)
            .filter(isWebUrl);
        if (anchors.length) return anchors;
        // The editing view renders cards without an anchor, and displays only the domain.
        const cardId = card.getAttribute('data-compid');
        const fiberKey = Object.keys(card).find(key => key.startsWith('__reactInternalInstance$')
            || key.startsWith('__reactFiber$'));
        for (let fiber = card[fiberKey], depth = 0; cardId && fiber && depth < 6; fiber = fiber.return, depth++) {
            const store = fiber.memoizedProps?.store;
            if (store?.id === cardId && isWebUrl(store.link)) return [store.link];
        }
        const links = [];
        for (const element of [card, ...card.querySelectorAll('[data-linkdata]')]) {
            try {
                const data = JSON.parse(element.getAttribute('data-linkdata'));
                if (isWebUrl(data?.link)) {
                    links.push(data.link);
                } else if (typeof data?.url === 'string') {
                    links.push(data.url);
                }
            } catch {
                // Some editor versions only expose the anchor's href.
            }
        }
        return links;
    })''')
    # input_body는 뒤에서부터 삽입한다. 본문 순서로 번호를 붙이되 순서 변경은 허용한다.
    remaining: dict[str, list[int]] = {}
    for number, url in enumerate(reversed(inserted_urls), start=1):
        remaining.setdefault(_link_url_key(url), []).append(number)
    differences = []
    for number, links in enumerate(destinations, start=1):
        card_urls = {_link_url_key(url) for url in links if url.startswith(('http://', 'https://'))}
        if len(card_urls) != 1:
            differences.append(f'목적지 불명 카드={number}번, 주소 수={len(card_urls)}')
            continue
        key = card_urls.pop()
        if remaining.get(key):
            remaining[key].pop(0)
        else:
            differences.append(f'예상 외 카드={_card_reference(number, key)}')
    for key, numbers in remaining.items():
        differences.extend(f'미확인 출처={_card_reference(n, key)}' for n in numbers)
    if not differences:
        return
    for detail in differences:
        print(f'진단: 링크 카드 대조 - {detail}', flush=True)
    summary = f'예상={len(inserted_urls)}개, 실제={len(destinations)}개'
    raise EditorError(f'링크 카드의 주소 또는 개수가 예상과 달라 {action}을 중단했습니다. {summary} 작성 탭을 확인하세요.')


def _apply_link(frame: Any, anchor_text: str, occurrence_index: int, url: str, *, link_number: int = 1) -> bool | None:
    """제목 다음 문단의 임시 문구를 등장 순번으로 찾아 미리보기 카드로 바꾼다.

    input_body가 본문 전체 타이핑을 다 끝낸 뒤에만 이 함수를 호출한다(이유는
    input_body의 docstring 참조 — 서식 적용 직후 "다음 입력 서식"이 뒤에 오는
    텍스트에 번지는 문제를 피하기 위함). 실측 DOM 기준 흐름: 링크 버튼(oglink) 클릭
    -> 팝업의 URL 입력창에 url 입력 -> 돋보기(검색) 버튼 클릭해 OG 미리보기 로드 ->
    확인 버튼(미리보기가 로드돼야 활성화) 클릭.

    링크 버튼 클릭에 force=True를 쓴다.
    (라이브 디버깅으로 확인: 드래그로 만든 네이티브 선택이 수백 ms 안에 저절로
    collapse돼서, Playwright 기본 click()의 액션 전 대기 시간만으로도 팝업이 안 열리는
    경우가 실측 확인됨). 링크 버튼은 문서 상단 고정 툴바에 있어 마우스 이동 거리가
    더 길고 그만큼 collapse 위험도 커서 특히 중요하다.

    실패 시(예: url이 OG 메타데이터를 못 불러오는 경우 — 실측 확인, "링크 정보를
    불러오는 데 실패했습니다" 토스트가 뜨고 확인 버튼이 계속 비활성 상태로 남음)
    돋보기(검색)를 최대 LINK_SEARCH_RETRY_COUNT번까지 다시 눌러 재시도한다 —
    응답 지연에만 다시 요청한다. 팝업이 닫혔고 카드 삽입을 요청한 적이 없으면
    None을 반환한다. 결과를 확정할 수 없는 실패는 False를 반환한다.
    """
    try:
        domain = urlparse(url).hostname or '확인 불가'
    except ValueError:
        domain = '확인 불가'
    started = monotonic()
    attempt = 0
    stage = '링크 문구 선택'
    url_input = frame.locator(LINK_URL_INPUT_SELECTOR)
    preview_error = frame.get_by_text(LINK_PREVIEW_ERROR_TEXT, exact=False).first
    preview_failed = False
    submission_started = False
    try:
        if not _select_text_occurrence(frame, anchor_text, occurrence_index):
            raise EditorError('선택할 링크 문구를 찾지 못했습니다.')
        stage = '링크 팝업 열기'
        frame.locator(LINK_BUTTON_SELECTOR).click(timeout=LINK_STYLE_TIMEOUT_MS, force=True)
        stage = 'URL 입력'
        url_input.fill(url, timeout=LINK_STYLE_TIMEOUT_MS)
        confirm = frame.locator(LINK_CONFIRM_BUTTON_SELECTOR + ':visible:enabled')
        for attempt in range(1, LINK_SEARCH_RETRY_COUNT + 1):
            try:
                stage = '미리보기 요청 주소 확인'
                if url_input.input_value(timeout=LINK_STYLE_TIMEOUT_MS) != url:
                    raise EditorError('미리보기 요청 전에 링크 입력값이 변경되었습니다.')
                stage = '미리보기 요청'
                frame.locator(LINK_SEARCH_BUTTON_SELECTOR).click(timeout=LINK_STYLE_TIMEOUT_MS)
                stage = '미리보기 응답 대기'
                if preview_error.is_visible() and not confirm.is_visible():
                    preview_failed = True
                    raise EditorError("미리보기 정보를 불러오지 못했습니다.")
                confirm.wait_for(state='visible', timeout=LINK_STYLE_TIMEOUT_MS * 2)
                break
            except PlaywrightTimeoutError as exc:
                if stage == '미리보기 응답 대기' and (
                    preview_error.is_visible() or attempt == LINK_SEARCH_RETRY_COUNT
                ):
                    preview_failed = True
                    raise
                if attempt == LINK_SEARCH_RETRY_COUNT:
                    raise
                print(f'진단: 링크 미리보기 재시도 - 번호={link_number}, 도메인={domain}, 단계={stage}, '
                      f'시도={attempt}/{LINK_SEARCH_RETRY_COUNT}, 경과={monotonic() - started:.2f}초, '
                      f'{_editor_error_detail(exc)}', flush=True)
        stage = '카드 삽입 확인 버튼 조작 가능 대기'
        try:
            confirm.click(trial=True, timeout=LINK_STYLE_TIMEOUT_MS)
        except PlaywrightTimeoutError as exc:
            print(f'진단: 링크 확인 버튼 대기 재시도 - 번호={link_number}, 도메인={domain}, '
                  f'{_editor_error_detail(exc)}', flush=True)
            confirm.click(trial=True, timeout=LINK_STYLE_TIMEOUT_MS)
        cards = frame.locator(LINK_CARD_SELECTOR)
        new_card = cards.nth(cards.count())
        stage = '카드 삽입 주소 확인'
        if url_input.input_value(timeout=LINK_STYLE_TIMEOUT_MS) != url:
            raise EditorError('카드 삽입 전에 링크 입력값이 변경되었습니다.')
        stage = '카드 삽입 확인 버튼 클릭'
        submission_started = True
        try:
            confirm.click(timeout=LINK_STYLE_TIMEOUT_MS)
        except PlaywrightTimeoutError:
            # The click may have reached the editor. Check its effect without submitting again.
            if not new_card.is_visible() or url_input.is_visible():
                raise
            return True
        stage = '링크 팝업 닫힘 확인'
        url_input.wait_for(state='hidden', timeout=LINK_STYLE_TIMEOUT_MS)
        stage = '새 링크 카드 삽입 확인'
        new_card.wait_for(state='visible', timeout=LINK_STYLE_TIMEOUT_MS)
        return True
    except (PlaywrightError, EditorError) as exc:
        if preview_failed:
            diagnosis = '링크 미리보기 실패'
        elif submission_started:
            diagnosis = '링크 미적용 또는 결과 불명'
        else:
            diagnosis = '링크 삽입 요청 전 실패'
        print(f'진단: {diagnosis} - 번호={link_number}, 도메인={domain}, 단계={stage}, '
              f'미리보기 시도={attempt}/{LINK_SEARCH_RETRY_COUNT}, 경과={monotonic() - started:.2f}초, '
              f'{_editor_error_detail(exc)}', flush=True)
        try:
            close_button = frame.locator(LINK_POPUP_CLOSE_BUTTON_SELECTOR + ':visible')
            if url_input.is_visible():
                print(f'진단: 링크 팝업 닫기 요청 - 번호={link_number}', flush=True)
                try:
                    close_button.click(timeout=POPUP_CHECK_TIMEOUT_MS)
                except PlaywrightTimeoutError as close_error:
                    # The click may have closed the popup before Playwright returned.
                    print(f'진단: 링크 팝업 닫기 조작 시간 초과 - 번호={link_number}, '
                          f'{_editor_error_detail(close_error)}', flush=True)
            url_input.wait_for(state='hidden', timeout=POPUP_CHECK_TIMEOUT_MS)
            close_button.wait_for(state='hidden', timeout=POPUP_CHECK_TIMEOUT_MS)
            print(f'진단: 링크 팝업 닫힘 확인 - 번호={link_number}', flush=True)
            if not submission_started:
                return None
        except PlaywrightError as cleanup_error:
            print(f'진단: 링크 팝업 정리 실패 - 번호={link_number}, {_editor_error_detail(cleanup_error)}', flush=True)
        return False


def publish(page: Any, category: str | None, *, inserted_urls: list[str]) -> None:
    """텍스트/role 기반 셀렉터로 발행 버튼을 클릭해 옵션 패널을 연 뒤 최종 발행한다 (F008).

    해시 클래스 셀렉터는 사용하지 않으며, 발행 버튼 -> 카테고리/공개설정 패널
    -> 최종 발행 버튼의 2단계 흐름으로 처리한다. 발행 버튼과 패널은 페이지가
    아니라 `#mainFrame` 내부에 위치하고(role="dialog"가 아님), "발행" 텍스트는
    상단 버튼과 패널 확인 버튼에 모두 존재하므로 first/last로 구분한다.
    카테고리 드롭다운은 고정 aria-label("카테고리 목록 버튼")로 식별한다.
    """
    frame = page.frame_locator("#mainFrame")

    verify_link_cards(frame, inserted_urls)
    frame.get_by_role("button", name="발행", exact=True).first.click()

    category_dropdown = frame.get_by_role("button", name="카테고리 목록 버튼")
    category_dropdown.wait_for(state="visible", timeout=DEFAULT_TIMEOUT_MS)

    if category:
        print(f"진행 상황: 카테고리 선택 - {category}")
        category_dropdown.click()
        frame.get_by_text(category, exact=True).first.click()

    frame.get_by_role("button", name="발행", exact=True).last.click()

    try:
        page.wait_for_url(PUBLISHED_URL_PATTERN, timeout=DEFAULT_TIMEOUT_MS)
    except Exception as exc:
        raise EditorError(
            f"발행 완료를 확인할 수 없습니다 (기대 URL 패턴: {PUBLISHED_URL_PATTERN.pattern})."
        ) from exc


@contextmanager
def draft_stage(label: str):
    started = monotonic()
    print(f"진단: {label} 시작", flush=True)
    try:
        yield
    except Exception as exc:
        print(f"진단: {label} 실패 ({monotonic() - started:.2f}초, {type(exc).__name__})", flush=True)
        raise
    else:
        print(f"진단: {label} 완료 ({monotonic() - started:.2f}초)", flush=True)


_DRAFT_NOTICE_PATTERN = r"^\s*임시\s*저장(?:이)?\s*(?:완료\s*)?되었\s*습니다[.!]?\s*$"
_WATCH_DRAFT_NOTICE = """({ marker, pattern }) => {
    const expected = new RegExp(pattern);
    const root = document.body;
    const isNotice = el => expected.test(el.textContent) && el.getClientRects().length &&
        getComputedStyle(el).visibility === 'visible' &&
        !el.closest('.se-component, [contenteditable="true"]');
    const check = node => {
        const el = node.nodeType === Node.TEXT_NODE ? node.parentElement : node;
        if (!(el instanceof HTMLElement) || !el.isConnected) return false;
        if (isNotice(el)) return true;
        const text = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
        for (let part = text.nextNode(); part; part = text.nextNode()) {
            if (isNotice(part.parentElement)) return true;
        }
        return false;
    };
    const observer = new MutationObserver(records => {
        for (const record of records) {
            const nodes = record.type === 'childList' ? record.addedNodes : [record.target];
            if ([...nodes].some(check)) {
                observer.disconnect();
                console.info(marker);
                return;
            }
        }
    });
    observer.observe(root, { subtree: true, childList: true, characterData: true, attributes: true,
        attributeFilter: ['class', 'style', 'hidden'] });
    window[marker] = observer;
}"""


def save_draft(page: Any) -> bool:
    """실제 발행 대신 임시저장으로 글을 남긴다.

    publish()와 달리 옵션 패널/최종 확인 없이 상단 툴바의 "저장" 버튼(실측: 접근성
    이름이 "저장"이고 옆의 숫자 배지는 별도 요소) 한 번으로 끝나는 단발 동작이다.
    자동화가 실수로 바로 발행해버리는 사고를 막기 위해 main.py는 이 함수를 기본으로
    호출한다(발행은 사람이 네이버 블로그 글쓰기 화면에서 직접 확인 후 진행).

    기존 알림이 사라지면 편집 프레임과 바깥 페이지의 새 알림을 감시한 뒤
    저장 버튼을 누른다. 새 확인 알림을 감지하지 못하면 결과 불명으로 반환한다.
    """
    frame = page.frame_locator("#mainFrame")
    marker = f"draft-confirmation-{uuid4().hex}"
    watched = []
    response_statuses = []
    watching_responses = False

    def record_response(response):
        if response.request.method in {"POST", "PUT", "PATCH"} and urlparse(response.url).hostname == "blog.naver.com":
            response_statuses.append(response.status)

    try:
        with draft_stage("기존 임시저장 알림 사라짐 대기"):
            editor_frame = page.locator("#mainFrame").element_handle(timeout=DEFAULT_TIMEOUT_MS).content_frame()
            if editor_frame is None:
                raise EditorError('임시저장 화면의 프레임을 확인하지 못했습니다.')
            for scope in (page.main_frame, editor_frame):
                outside_content = scope.locator(
                    ':visible:not(.se-component, .se-component *, [contenteditable="true"], [contenteditable="true"] *)')
                notice = scope.get_by_text(re.compile(_DRAFT_NOTICE_PATTERN)).and_(outside_content)
                notice.first.wait_for(state="hidden", timeout=DEFAULT_TIMEOUT_MS)

        with draft_stage("임시저장 확인 알림 감시 준비"):
            for scope in (page.main_frame, editor_frame):
                scope.evaluate(_WATCH_DRAFT_NOTICE, {"marker": marker, "pattern": _DRAFT_NOTICE_PATTERN})
                watched.append(scope)

        page.on("response", record_response)
        watching_responses = True
        with page.expect_console_message(lambda msg: msg.text == marker, timeout=DEFAULT_TIMEOUT_MS) as confirmation:
            with draft_stage("저장 버튼 클릭"):
                frame.get_by_role("button", name="저장", exact=True).click()
            with draft_stage("새 임시저장 확인 알림 대기"):
                _ = confirmation.value
        return True
    except (PlaywrightError, EditorError) as exc:
        browser = page.context.browser
        if browser is not None and not browser.is_connected():
            print("진단: 임시저장 처리 중 Chrome 연결이 끊겼습니다.", flush=True)
        elif page.is_closed():
            print("진단: 임시저장 처리 중 에디터 탭이 닫혔습니다.", flush=True)
        elif type(exc).__name__ == "TargetClosedError":
            print("진단: 임시저장 처리 중 에디터 연결 대상이 종료됐습니다.", flush=True)
        if watching_responses:
            statuses = ", ".join(map(str, sorted(set(response_statuses)))) or "응답 감지 없음"
            print(f"진단: 네이버 블로그 변경 요청의 HTTP 상태={statuses} (저장 확인 신호 아님)", flush=True)
        return False
    finally:
        if watching_responses:
            page.remove_listener("response", record_response)
        for scope in watched:
            try:
                scope.evaluate("key => { window[key]?.disconnect(); delete window[key]; }", marker)
            except PlaywrightError:
                pass
