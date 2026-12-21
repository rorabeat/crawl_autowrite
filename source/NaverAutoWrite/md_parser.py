# 구현 기능: F004
"""마크다운 파싱 모듈.

md 파일에서 제목(첫 H1), 본문 줄 리스트, 이미지 경로 목록을 추출하여
editor.py/image_uploader.py에 전달할 ParsedMarkdown으로 변환한다.
"""

from __future__ import annotations

import sys
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlparse

import mistune


_SOURCE_LINK = re.compile(r"(?<!!)\[([^\]\n]+)\]\((https?://[^\s)]+)\)|(?<![\w(])(https?://[^\s<>]+)")


def link_url_key(url: str) -> str:
    try:
        parts = urlparse(url)
        default_port = {"http": 80, "https": 443}.get(parts.scheme)
        credentials, separator, host = parts.netloc.rpartition("@")
        host = host.lower()
        if default_port and parts.port == default_port:
            host = host.rsplit(":", 1)[0]
        return parts._replace(netloc=credentials + separator + host, path=parts.path or "/").geturl()
    except ValueError:
        return url


def source_link_key(url: str) -> str:
    key = link_url_key(url)
    if any(key.startswith(f"{scheme}://{host}/") for scheme in ("http", "https")
           for host in ("okinawaobaksa.com", "www.okinawaobaksa.com")):
        return "https://www.okinawaobaksa.com/"
    return key


def _exclude_pdf_links(line: str) -> str:
    def omit(match: re.Match) -> str:
        label, linked, bare = match.groups()
        url = linked or bare.rstrip('.,;:!?)]>"')
        parts = urlparse(url)
        if not unquote(parts.path).lower().endswith('.pdf'):
            return match[0]
        # Preserve the wording of an inline sentence, never a standalone PDF entry.
        if (re.fullmatch(r'\s*(?:(?:[-*+]|\d+[.)])\s+)?(?:\*\*)?<?', line[:match.start()])
                and re.fullmatch(r'>?(?:\*\*)?\s*', line[match.end():])):
            return ''
        return label or bare[len(url):]

    result = _SOURCE_LINK.sub(omit, line)
    if result != line and re.fullmatch(r'\s*(?:(?:[-*+]|\d+[.)])\s+)?(?:\*\*\*\*)?<?\s*', result):
        return ''
    return result


def deduplicate_source_links(markdown: str) -> str:
    """Exclude PDF citations and keep the first link to each remaining source."""
    seen = set()
    output = []
    for line in markdown.splitlines(keepends=True):
        if ".pdf" in unquote(line).lower():
            line = _exclude_pdf_links(line)
        matches = list(_SOURCE_LINK.finditer(line))
        if not matches:
            output.append(line)
            continue
        chunks = []
        cursor = 0
        for match in matches:
            label, linked, bare = match.groups()
            url = linked or bare.rstrip(".,;:!?)]")
            key = source_link_key(url)
            if key in seen and len(matches) == 1 and re.fullmatch(r"\s*(?:[-*+]\s+)?", line[:match.start()]) and not line[match.end():].strip():
                break
            chunks.append(line[cursor:match.start()])
            if key not in seen:
                chunks.append(match[0])
            elif label is not None:
                chunks.append(label)
            else:
                chunks.append(bare[len(url):])
            seen.add(key)
            cursor = match.end()
        else:
            output.append("".join(chunks) + line[cursor:])
    return "".join(output)


@dataclass
class ImageRef:
    path: str
    is_local: bool


@dataclass
class ParsedMarkdown:
    title: str
    body_lines: list[str]
    images: list[ImageRef]


def _extract_title(tokens: list[dict]) -> str | None:
    for token in tokens:
        if token.get("type") == "heading" and token.get("attrs", {}).get("level") == 1:
            return "".join(
                child.get("raw", "") for child in token.get("children", [])
            )
    return None


def _extract_images(tokens: list[dict]) -> list[ImageRef]:
    """마크다운 토큰에서 이미지 참조를 뽑는다.

    mistune이 퍼센트 인코딩한 이미지 목적지를 파일 경로로 쓸 수 있게 복원한다.
    """
    images: list[ImageRef] = []
    for token in tokens:
        for child in token.get("children") or []:
            if child.get("type") == "image":
                url = child.get("attrs", {}).get("url", "")
                parsed_url = urlparse(url)
                is_local = not parsed_url.netloc and parsed_url.scheme not in ("http", "https")
                images.append(ImageRef(path=unquote(url), is_local=is_local))
    return images


def extract_markdown_images(text: str) -> list[ImageRef]:
    return _extract_images(mistune.create_markdown(renderer=None)(text))


def parse_markdown(md_path: str) -> ParsedMarkdown:
    """md 파일을 읽어 ParsedMarkdown을 반환한다 (F004).

    - title: 첫 번째 H1(`# 제목`) 텍스트
    - body_lines: 본문을 줄 단위로 분리한 리스트(제목 줄 제외)
    - images: `![alt](path)` 문법에서 추출한 이미지 경로 목록(로컬/원격 구분 포함)
    """
    path = Path(md_path)
    if not path.exists():
        print(f"에러: md 파일을 찾을 수 없습니다: {md_path}", file=sys.stderr)
        sys.exit(1)

    text = path.read_text(encoding="utf-8")
    # H1의 strong 토큰은 raw가 없어 제목 추출 전에 마커만 걷어낸다.
    text = re.sub(r"(?m)^[ \t]{0,3}#[ \t]+.*$", lambda m: re.sub(r"\*\*(.+?)\*\*", r"\1", m[0]), text)
    lines = text.splitlines()

    markdown = mistune.create_markdown(renderer=None)
    tokens = markdown(text)

    title = _extract_title(tokens)
    if title is None:
        print(f"에러: md 파일에서 제목(H1)을 찾을 수 없습니다: {md_path}", file=sys.stderr)
        sys.exit(1)

    title_line = f"# {title}"
    body_lines = [line for line in lines if line.strip() != title_line]

    images = _extract_images(tokens)

    return ParsedMarkdown(title=title, body_lines=body_lines, images=images)
