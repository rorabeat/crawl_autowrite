# 구현 기능: F001, F013
"""CLI 진입점 골격.

인자 파싱, 전체 실행 순서 조율(config -> md_parser -> naver_login -> editor ->
image_uploader), 진행 상황 로그 출력을 담당한다. 각 모듈 호출부는 이후
Task 010(메인 오케스트레이션)에서 실제로 연결한다.
"""

from __future__ import annotations

import argparse
import os
import hashlib
import sys
from pathlib import Path
from uuid import uuid4

# A frozen GUI can pass its private DLL search directory to this external
# Python process. Reset it before importing asyncio/Playwright (Winsock).
if sys.platform == "win32":
    import ctypes
    # Older GUI builds may launch this script with an incomplete environment.
    # Winsock needs the Windows directory even before Playwright is imported.
    if not os.environ.get("SystemRoot"):
        windows_dir = ctypes.create_unicode_buffer(32768)
        if not ctypes.windll.kernel32.GetWindowsDirectoryW(windows_dir, len(windows_dir)):
            raise ctypes.WinError()
        os.environ["SystemRoot"] = windows_dir.value
    if not ctypes.windll.kernel32.SetDllDirectoryW(None):
        raise ctypes.WinError()

from playwright.sync_api import sync_playwright

import editor
import naver_login
from config import load_config
from md_parser import parse_markdown


def build_parser() -> argparse.ArgumentParser:
    """--md/--blog-id/--headless/--session-file 인자를 정의한다 (F001)."""
    parser = argparse.ArgumentParser(
        prog="main.py",
        description="md 초안을 네이버 블로그에 임시저장하는 CLI",
    )
    parser.add_argument("--md", required=True, help="입력 마크다운 파일 경로")
    parser.add_argument(
        "--blog-id", default=None, help="대상 블로그 ID (기본값: .env의 NAVER_BLOG_ID)"
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="헤드리스 모드로 실행 (기본값: headed, CAPTCHA/2FA 수동 대응을 위함)",
    )
    parser.add_argument(
        "--session-file",
        default=str(Path(__file__).resolve().parent / ".naver_session" / "storage_state.json"),
        help="세션 상태 파일 경로 (기본값: 실행 위치와 무관하게 이 스크립트 기준 고정 경로)",
    )
    return parser


def main() -> int:
    naver_login.start_cancel_watchdog()
    args = build_parser().parse_args()

    draft = Path(args.md).resolve()
    journal = os.environ.get("NAVER_SAVE_JOURNAL") or str(
        draft.parent / ('.save-intent-' + hashlib.sha256(str(draft).encode('utf-8')).hexdigest() + '.json'))
    confirmation = os.environ.get("NAVER_SAVE_CONFIRMED")
    editor_opened = os.environ.get("NAVER_EDITOR_OPENED")
    confirmed_path = Path(confirmation) if confirmation else None
    has_confirmation = confirmed_path is not None and confirmed_path.is_file()
    if has_confirmation and confirmed_path.stat().st_size:
        print("진단: 이미 확인된 임시저장 기록이 있습니다.", flush=True)
        return 0
    if has_confirmation or Path(journal).exists():
        print("진단: 이전 임시저장 결과 확인 대기 중 (저장 버튼 미실행)", flush=True)
        print("에러: 이전 임시저장 결과가 불명입니다. 네이버에서 결과를 확인하세요.", file=sys.stderr)
        return naver_login.RC_SAVE_UNKNOWN

    with editor.draft_stage("임시저장 설정 및 초안 읽기"):
        config = load_config(args.blog_id, args.session_file)
        parsed = parse_markdown(args.md)
    print(f"진단: 글 제목={' '.join(parsed.title.split())}", flush=True)

    with sync_playwright() as playwright:
        profile = os.environ.get("NAVER_CHROME_PROFILE")
        if not profile:
            print("진단: 발행용 Chrome 프로필 설정 누락", flush=True)
            print("에러: 발행용 Chrome에 직접 로그인한 뒤 다시 실행하세요.", file=sys.stderr)
            return 8
        from login_session.session import chrome_session, require_chrome_auth
        page = None
        browser = None
        saved = False
        link_retry_pages = []

        def report_editor_state():
            if browser is not None and not browser.is_connected():
                print("진단: 오류 처리 시 Chrome 연결이 끊겨 있습니다.", flush=True)
            elif page is not None and page.is_closed():
                print("진단: 오류 처리 시 작성 탭이 이미 닫혀 있습니다.", flush=True)
            elif page is not None:
                print("진단: 작성 중인 에디터 탭을 유지합니다. 자동으로 임시저장하거나 재시도하지 않습니다.", flush=True)

        try:
            recovery_tab_url = f"about:blank#naver-draft-{uuid4().hex}"
            with chrome_session(playwright, Path(profile), restart_if_idle=True,
                                recovery_tab_url=recovery_tab_url) as context:
                browser = context.browser
                with editor.draft_stage("본문 입력 전 인증 확인"):
                    require_chrome_auth(context)

                recovery_page = next((tab for tab in context.pages if tab.url == recovery_tab_url), None)

                # Late uploads must never race a second insertion in the same draft.
                retried_table = False
                image_failures: dict[int, int] = {}
                retried_link_keys: set[str] = set()
                omitted_link_keys: set[str] = set()
                while True:
                    with editor.draft_stage("에디터 진입"):
                        page = recovery_page if recovery_page is not None else context.new_page()
                        recovery_page = None
                        page.on("crash", lambda _: print("진단: 작성 탭의 렌더러가 비정상 종료됐습니다.", flush=True))
                        page.on("close", lambda closed: print(
                            "진단: 임시저장 완료 후 앱이 작성 탭을 닫았습니다." if saved
                            else "진단: 저장 확인 전 작성 탭이 닫혔습니다.", flush=True))
                        frame = editor.open_editor(page, config.blog_id)
                        if editor_opened:
                            Path(editor_opened).touch()

                    with editor.guard_editor_paste(frame):
                        try:
                            with editor.draft_stage("제목 입력"):
                                editor.input_title(frame, parsed.title)
                            with editor.draft_stage("본문 입력"):
                                inserted_urls = editor.input_body(
                                    frame, parsed, base_dir=draft.parent, image_failures=image_failures,
                                    omitted_link_keys=omitted_link_keys,
                                )
                        except editor.LinkInsertionError as exc:
                            if page.is_closed() or not browser.is_connected() or exc.source_key in omitted_link_keys:
                                raise
                            # A timed-out confirmation may still have changed this tab's body.
                            link_retry_pages.append(page)
                            if exc.source_key in retried_link_keys:
                                omitted_link_keys.add(exc.source_key)
                                print(f"진단: 링크 제외 후 새 탭에서 재작성 - 번호={exc.number}", flush=True)
                            else:
                                retried_link_keys.add(exc.source_key)
                                print(f"진단: 링크 재시도 - 번호={exc.number}, 새 탭에서 다시 작성 (1/1)", flush=True)
                            continue
                        except editor.ImageUploadTimeout:
                            if page.is_closed() or not browser.is_connected():
                                raise
                            print("진단: 이미지 업로드 복구 - 늦게 추가될 수 있는 사진을 피하기 위해 새 탭에서 본문을 다시 입력합니다.", flush=True)
                            continue
                        except editor.NativeTableError:
                            if retried_table or page.is_closed() or not browser.is_connected():
                                raise
                            retried_table = True
                            print("진단: 표 작성 재시도 - 첫 탭을 유지하고 새 탭에서 표를 다시 만듭니다 (1/1).", flush=True)
                            continue

                        with editor.draft_stage("임시저장 직전 인증 재확인"):
                            require_chrome_auth(context)
                        with editor.draft_stage("임시저장 직전 링크 카드 검증"):
                            editor.verify_link_cards(frame, inserted_urls, draft=True)
                        if omitted_link_keys:
                            print(f"진단: 실패한 링크와 문구 제외 - {len(omitted_link_keys)}건", flush=True)
                        with editor.draft_stage("중복 저장 방지 기록 생성"):
                            with open(journal, "x", encoding="utf-8") as marker:
                                marker.write("save outcome uncertain\n")
                                marker.flush()
                                os.fsync(marker.fileno())
                        save_confirmed = editor.save_draft(page)
                    break
                if not save_confirmed:
                    print("에러: 임시저장 결과를 확인하지 못했습니다. 네이버 임시저장 목록을 확인하세요. 자동 재시도하지 않습니다.", file=sys.stderr)
                    report_editor_state()
                    return naver_login.RC_SAVE_UNKNOWN
                with editor.draft_stage("임시저장 결과 기록"):
                    if confirmation:
                        Path(journal).replace(confirmation)
                    else:
                        Path(journal).unlink()
                print("진행 상황: 임시저장 완료 — 최종 발행은 네이버에서 직접 진행하세요.", flush=True)
                saved = True
                return 0
        except (
            naver_login.LoginFailedError,
            naver_login.AuthChallengeTimeoutError,
            naver_login.SessionVerificationError,
            editor.EditorError,
        ) as exc:
            print(f"에러: {exc}", file=sys.stderr, flush=True)
            report_editor_state()
            return naver_login.RC_SAVE_UNKNOWN if Path(journal).exists() else naver_login.result_code(exc)
        except Exception as exc:
            print(f"에러: 네이버 임시저장 처리 중 예외 발생 ({type(exc).__name__})", file=sys.stderr, flush=True)
            report_editor_state()
            return naver_login.RC_SAVE_UNKNOWN if Path(journal).exists() else 1
        finally:
            if saved:
                for written_page in [page, *link_retry_pages]:
                    try:
                        if not written_page.is_closed():
                            written_page.close()
                    except Exception as exc:
                        print(f"진단: 임시저장 완료 후 작성 탭 정리 오류 ({type(exc).__name__})", flush=True)


if __name__ == "__main__":
    try:
        rc = main()
    except KeyboardInterrupt:
        rc = naver_login.RC_CANCELED
    except (naver_login.LoginFailedError, naver_login.AuthChallengeTimeoutError, naver_login.SessionVerificationError) as exc:
        print(f"에러: {exc}", file=sys.stderr)
        rc = naver_login.result_code(exc)
    except Exception as exc:
        print(f"에러: 임시저장 CLI 처리 중 예외 발생 ({type(exc).__name__})", file=sys.stderr, flush=True)
        rc = 1
    naver_login.acknowledge_cancel()
    sys.exit(rc)
