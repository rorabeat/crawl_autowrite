"""네이버 스마트에디터의 사진 선택과 업로드 완료 확인."""
from __future__ import annotations

import re
import sys
from pathlib import Path
from time import monotonic
from typing import Any

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from naver_login import DEFAULT_TIMEOUT_MS

UPLOAD_SAFETY_DELAY_MS = 1_500
PHOTO_BUTTON_SELECTOR = 'button[data-group="documentToolbar"][data-name="image"]:visible'
UPLOAD_PROGRESS = re.compile(r"^\s*업로드\s*(?:준비\s*)?중(?:입니다)?[.…\s]*$")
# A component can contain several wrappers. Count each actual image only once.
IMAGE_SELECTOR = ".se-image img, .se-module-image img"
LOADING_SELECTOR = ".se-image-loading, .se-image-resource-loading, [data-uploading='true']"


class UploadConfirmationTimeout(PlaywrightTimeoutError):
    """The file may already have reached the editor."""


def _wait_for_upload(frame, images, before):
    page = frame.owner.page
    progress = [scope.get_by_text(UPLOAD_PROGRESS) for scope in (frame, page)]
    loading = frame.locator(LOADING_SELECTOR)
    deadline = monotonic() + DEFAULT_TIMEOUT_MS / 1000
    ready_since = None
    while True:
        count, loaded = images.evaluate_all("""imgs => {
            const last = imgs.at(-1);
            return [imgs.length, !!last && last.complete && last.naturalWidth > 0];
        }""")
        busy = any(locator.evaluate_all(
            "nodes => nodes.some(n => n.getClientRects().length && getComputedStyle(n).visibility !== 'hidden')"
        ) for locator in [loading, *progress])
        now = monotonic()
        if count == before + 1 and loaded and not busy:
            if ready_since is None:
                ready_since = now
            if (now - ready_since) * 1000 >= UPLOAD_SAFETY_DELAY_MS:
                return
        else:
            ready_since = None
        if now >= deadline:
            raise PlaywrightTimeoutError(
                f"사진 완료 미확인 (이전={before}, 현재={count}, 로드={loaded}, 진행 표시={busy})")
        page.wait_for_timeout(200)


def upload_image(frame: Any, image_path: str) -> bool:
    if not Path(image_path).exists():
        print(f"에러: 이미지 파일을 찾을 수 없습니다: {image_path}", file=sys.stderr)
        return False

    page = frame.owner.page
    images = frame.locator(IMAGE_SELECTOR)
    before = images.count()
    stage = "사진 버튼 클릭"
    try:
        # The visible label is aria-hidden. The tooltip can change the accessible name.
        button = frame.locator(PHOTO_BUTTON_SELECTOR)
        if not button.count():
            button = frame.get_by_role("button", name=re.compile(r"^사진(?: 추가)?$"))
        # Intercept before clicking so the native file dialog cannot block the editor.
        with page.expect_file_chooser(timeout=DEFAULT_TIMEOUT_MS) as chooser:
            button.click(timeout=DEFAULT_TIMEOUT_MS)
            stage = "파일 선택창 대기"
        stage = "파일 전달"
        chooser.value.set_files(image_path, timeout=DEFAULT_TIMEOUT_MS)
        stage = "새 사진 로드 및 업로드 진행 표시 종료"
        _wait_for_upload(frame, images, before)
    except PlaywrightTimeoutError as exc:
        detail = str(exc) if str(exc).startswith("사진 완료 미확인") else ""
        print(f"진단: 이미지 업로드 시간 초과 - {stage} {detail}", flush=True)
        if stage in ("파일 전달", "새 사진 로드 및 업로드 진행 표시 종료"):
            raise UploadConfirmationTimeout(str(exc)) from exc
        raise
    return True
