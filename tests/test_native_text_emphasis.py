"""Check native emphasis without visiting Naver or using a saved browser profile."""

from types import SimpleNamespace
from unittest.mock import MagicMock

from playwright.sync_api import sync_playwright

from source.core import pipeline
from .test_editor_recovery import editor


def test_generation_prompt_uses_short_phrases_only_in_body():
    for backend in ("codex", "claude"):
        prompt = pipeline._build_generation_prompt(pipeline.PipelineContext(keyword="샘플"), [], backend)
        assert prompt.count("1~5곳에 `**핵심 구절**`") == 1
        assert "제목, 소제목, 표, 링크, 이미지 설명" in prompt


def test_draft_reports_success_with_unverified_emphasis_in_diagnostics(monkeypatch, tmp_path):
    monkeypatch.setattr(pipeline.config, "PUBLISH_LOG_DIR", tmp_path / "log")
    monkeypatch.setattr(pipeline.image_optimizer, "prepare_publish_images", lambda *args: (args[0], None))

    def run(*args, on_output, **options):
        for step in ("글자색 도구 열기", "복원 색상 확인"):
            on_output(f"진단: 강조 미적용 또는 결과 불명 - 번호=1, 단계={step}, 예외=TimeoutError")
        return 0

    monkeypatch.setattr(pipeline.subprocess_runner, "run", run)
    assert pipeline.run_publish(tmp_path / "글.md", tmp_path) == ("success", "핵심어 강조 미적용 또는 결과 불명 1건")
    (log,) = (tmp_path / "log").glob("*.txt")
    assert log.name.endswith("1건 경고.txt")
    saved = log.read_text(encoding="utf-8")
    assert "핵심어 강조 미적용 또는 결과 불명 1건" in saved
    assert "단계=글자색 도구 열기" in saved


def test_emphasis_targets_only_valid_runs(editor, monkeypatch, tmp_path):
    events = []
    section = MagicMock()
    section.type.side_effect = lambda text, **options: events.append(("text", text))
    monkeypatch.setattr(editor, "_current_text_section", lambda frame: section)
    monkeypatch.setattr(editor, "_tail_style", lambda *a: {"color": "rgb(0, 0, 0)", "bold": False})
    def highlight(frame, text, number, base):
        events.append((number, text))
        return True
    monkeypatch.setattr(editor, "_type_emphasis", highlight)
    def insert_link(frame, text, url, *, link_number):
        events.append(("link", text, link_number))
        return True
    monkeypatch.setattr(editor, "_insert_titled_link", insert_link)
    parsed = SimpleNamespace(body_lines=[
        "**출처**", "**[가격](https://example.test)**", "가격은 **가격**과 같아요. **가격** 확인",
        "시간 **서비스시간** **기간** **예약** **위치** **추가**",
        "**끝난 문장입니다.**", "#해시 **태그**",
    ], images=[])
    editor.input_body(MagicMock(), parsed, tmp_path)
    assert [x for x in events if isinstance(x[0], int)] == [
        (1, "가격"), (2, "서비스시간"), (3, "기간"), (4, "예약"), (5, "위치")]
    assert events[1] == ("link", "가격", 1)
    assert "".join(x[1] for x in events) == (
        "출처가격가격은 가격과 같아요. 가격 확인시간 서비스시간 기간 예약 위치 추가끝난 문장입니다.#해시 태그")


def test_title_markers_keep_words(editor, tmp_path):
    from md_parser import parse_markdown
    path = tmp_path / "example.md"
    path.write_text("# 제목 **가격**\n본문", encoding="utf-8")
    parsed = parse_markdown(str(path))
    assert parsed.title == "제목 가격"
    assert parsed.body_lines == ["본문"]


def test_native_font_color_and_bold_keep_surrounding_text_plain(editor, capsys):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        page = browser.new_page()
        page.set_content('''
            <style>html { scroll-behavior: smooth; }</style>
            <div style="height: 800px"></div>
            <iframe id="mainFrame" style="width:900px;height:350px;border:12px solid"></iframe>
        ''')
        frame = page.frame_locator("#mainFrame")
        body = frame.locator("body")
        body.evaluate("""body => {
            document.documentElement.style.scrollBehavior = 'smooth';
            body.style.font = '20px Arial, sans-serif';
            body.innerHTML = `
                <div style="position: sticky; top: 0">
                    <button title="글자색">글자색</button>
                    <div id="palette" hidden>
                        <button class="se-color-palette" data-color="#123456">기본</button><button class="se-color-palette" data-color="#ffeeee">옅은 분홍</button>
                        <button class="se-color-palette" data-color="#d00052">분홍</button>
                        <button class="se-color-palette" title="#d00052">최근 분홍</button>
                    </div>
                </div>
                <div style="height: 800px"></div>
                <div class="se-section-text" style="color:#123456;width:145px" contenteditable="true"><p class="se-text-paragraph"><br></p></div>
            `;
            const toolbar = body.querySelector('button[title="글자색"]');
            const palette = body.querySelector('#palette');
            for (const button of body.querySelectorAll('button')) {
                button.onmousedown = event => event.preventDefault();
            }
            toolbar.onclick = () => { palette.hidden = false; };
            for (const button of palette.querySelectorAll('button')) {
                button.onclick = () => {
                    document.execCommand('foreColor', false, button.dataset.color || button.title);
                    palette.hidden = true;
                };
            }
        }""")
        editor.HIGHLIGHT_TIMEOUT_MS = 500
        editor.EDITOR_CONTROL_TIMEOUT_MS = 1500

        section = editor._current_text_section(frame)
        for _ in range(10):
            section.evaluate('s => s.innerHTML = \'<p class="se-text-paragraph"><br></p>\'')
            section.click()
            raw = ("가격 **주당 267.35달러를 현금으로 지급** 안내 **기간** 확인 "
                   "**최소 3분의 2 주주 승인** 또는 **30일** 이내 **무료 취소** 가능")
            result, count = editor._type_emphasis_runs(frame, raw, set())
            assert section.inner_text().replace("\xa0", " ") == result == raw.replace("**", "")
            assert count == 5
            targets = ("주당 267.35달러를 현금으로 지급", "기간", "최소 3분의 2 주주 승인", "30일", "무료 취소")
            for phrase in (*targets, "가격", "안내", "확인", "또는", "이내", "가능"):
                status = editor._find_text_occurrence(frame, phrase, 0)
                active = phrase in targets
                assert status["bold"] == active
                assert status["colors"] == ["rgb(208, 0, 82)" if active else "rgb(18, 52, 86)"]
        assert "강조 미적용" not in capsys.readouterr().out
        section.evaluate('s => s.innerHTML = \'<p class="se-text-paragraph"><br></p>\'')
        parsed = SimpleNamespace(images=[], body_lines=[
            "가격은 **145억 달러**", "일반 문단", "**최소 3분의 2 주주 승인**이 필요합니다.", "**출처**",
        ])
        editor.input_body(frame, parsed, None)
        assert "핵심어 강조 검증 2/2건" in capsys.readouterr().out
        for phrase in ("일반 문단", "출처", "이 필요합니다."):
            status = editor._find_text_occurrence(frame, phrase, 0)
            assert not status["bold"] and status["colors"] == ["rgb(18, 52, 86)"]
        frame.locator('button[title="글자색"]').evaluate("button => button.remove()")
        assert editor._type_emphasis_runs(frame, "**후속 문장**", set()) == ("후속 문장", 0)
        assert "번호=1, 단계=글자색 도구 열기" in capsys.readouterr().out
        assert section.inner_text().count("후속 문장") == 1
        browser.close()

def test_publish_warning_is_not_a_save_failure():
    assert pipeline._publish_step("success", "강조 경고") == {"status": "success", "warning": "강조 경고"}
    assert pipeline._publish_step("failed", "저장 실패") == {"status": "failed", "error": "저장 실패"}


def test_exclusions_do_not_consume_limits(editor):
    seen = set()
    text = "**출처** **참고 자료** **#태그** **전체 문장입니다.** **30일** **30 일** **145억 달러**"
    runs = list(editor._emphasis_runs(text, seen))
    assert [phrase for phrase, n in runs if n] == ["30일", "145억 달러"]
    assert "".join(phrase for phrase, _ in runs) == text.replace("**", "")


def test_restore_failure_stops_before_next_run(editor, monkeypatch):
    import pytest
    frame = MagicMock()
    section = MagicMock()
    option = MagicMock()
    option.click.side_effect = [None, editor.EditorError("restore")]
    monkeypatch.setattr(editor, "_current_text_section", lambda f: section)
    monkeypatch.setattr(editor, "_color_option", lambda f, color: option)
    monkeypatch.setattr(editor, "_pink_font_swatch", lambda swatches: ("#bb005c", "rgb(187, 0, 92)"))
    monkeypatch.setattr(editor, "_tail_style", lambda *a: {"color": "rgb(0, 0, 0)", "bold": False})
    with pytest.raises(editor.EditorError, match="restore"):
        editor._type_emphasis_runs(frame, "**가격** 다음 문장", set())
    assert [call.args[0] for call in section.type.call_args_list] == ["가격"]
    assert frame.owner.page.keyboard.press.call_count == 2

def test_palette_retry_does_not_close_a_delayed_palette(editor, monkeypatch):
    button, swatches = MagicMock(), MagicMock()
    button.click.side_effect = editor.PlaywrightTimeoutError("slow")
    swatches.first.is_visible.side_effect = [False, True]
    editor._open_font_palette(MagicMock(), button, swatches)
    assert button.click.call_count == 1

    button, swatches = MagicMock(), MagicMock()
    swatches.first.is_visible.return_value = False
    button.click.side_effect = [editor.PlaywrightTimeoutError("slow"), None]
    monkeypatch.setattr(editor, "_dismiss_optional_popups", lambda frame: None)
    editor._open_font_palette(MagicMock(), button, swatches)
    assert button.click.call_count == 2
