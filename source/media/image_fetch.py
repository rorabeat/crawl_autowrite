"""Verify and crop reference photos, and download images for legacy search flows."""

import logging
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from urllib.parse import urldefrag, urljoin

import requests
from bs4 import BeautifulSoup
from PIL import Image, ImageOps, UnidentifiedImageError

logger = logging.getLogger(__name__)

_REQUEST_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; crawl_autowrite/1.0)"}
_REQUEST_TIMEOUT_SEC = 20
MAX_REFERENCE_BYTES = 20 * 1024 * 1024
_MAX_REFERENCE_PIXELS = 40_000_000


def source_page_links_photo(page_url: str, html: bytes, image_url: str) -> bool:
    """Confirm the direct image URL is present in the public source page's markup."""
    source = BeautifulSoup(html, "html.parser")
    base = source.find("base", href=True)
    try:
        base_url = urljoin(page_url, base["href"]) if base else page_url
    except ValueError:
        base_url = page_url
    target = urldefrag(image_url).url
    for element in source.find_all(["img", "source", "a", "link", "meta"]):
        urls = []
        if element.name in {"img", "source"}:
            urls.extend(element.get(attr, "") for attr in ("src", "data-src", "data-original", "data-lazy-src"))
            for attr in ("srcset", "data-srcset"):
                urls.extend(part.strip().split()[0] for part in element.get(attr, "").split(",") if part.strip())
        elif element.name == "a" or element.get("rel") == ["image_src"]:
            urls.append(element.get("href", ""))
        elif element.get("property", element.get("name", "")) in {"og:image", "og:image:url", "og:image:secure_url", "twitter:image"}:
            urls.append(element.get("content", ""))
        for url in urls:
            try:
                linked = urldefrag(urljoin(base_url, url.strip())).url if url else None
            except ValueError:
                continue
            if linked == target:
                return True
    return False


def crop_reference_square(original: bytes) -> tuple[bytes, dict]:
    """Decode the original and crop existing pixels after applying EXIF orientation."""
    if not 0 < len(original) <= MAX_REFERENCE_BYTES:
        raise ValueError("원본 사진이 비었거나 용량 제한을 초과했습니다.")
    try:
        with Image.open(BytesIO(original)) as source:
            if source.width * source.height > _MAX_REFERENCE_PIXELS:
                raise ValueError("원본 사진의 해상도가 너무 높습니다.")
            if getattr(source, "n_frames", 1) != 1:
                raise ValueError("움직이는 이미지는 실제 사진 후보로 사용할 수 없습니다.")
            image = ImageOps.exif_transpose(source)
            width, height = image.size
            side = min(width, height)
            left, top = (width - side) // 2, (height - side) // 2
            cropped = image.crop((left, top, left + side, top + side)).convert("RGB")
            output = BytesIO()
            cropped.save(output, format="JPEG", quality=93, subsampling=0)
    except (OSError, SyntaxError, Image.DecompressionBombError) as error:
        raise ValueError("원본을 사진 파일로 열 수 없습니다.") from error
    return output.getvalue(), {"source_sha256": sha256(original).hexdigest(),
                               "source_dimensions": [width, height], "output_dimensions": [side, side]}


def download_and_crop_square(url: str, dest_path: Path) -> bool:
    """url의 이미지를 받아 중앙 기준 정사각형으로 크롭한 뒤 dest_path(JPEG)에 저장한다.

    핵심 피사체가 중앙에 있다고 가정하고 짧은 변 기준으로 중앙을 크롭한다(가로가 길면
    좌우를, 세로가 길면 상하를 잘라낸다). 다운로드/디코딩 실패는 예외를 올리지 않고
    False를 반환한다 — 이미지 하나가 실패해도 나머지 이미지·글 작성 자체는 계속 진행돼야
    하기 때문이다(호출부가 실패를 로그만 남기고 넘어가도록).
    """
    try:
        response = requests.get(url, headers=_REQUEST_HEADERS, timeout=_REQUEST_TIMEOUT_SEC)
        response.raise_for_status()
        image = Image.open(BytesIO(response.content))
        image = image.convert("RGB")
    except (requests.RequestException, UnidentifiedImageError, OSError, ValueError) as exc:
        logger.warning("image_fetch.download_and_crop_square: 실패 url=%s (%s)", url, exc)
        return False

    width, height = image.size
    side = min(width, height)
    left = (width - side) // 2
    top = (height - side) // 2
    cropped = image.crop((left, top, left + side, top + side))

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    cropped.save(dest_path, "JPEG", quality=90)
    logger.info("image_fetch.download_and_crop_square: 저장됨 %s (원본 %dx%d → %dx%d)", dest_path, width, height, side, side)
    return True
