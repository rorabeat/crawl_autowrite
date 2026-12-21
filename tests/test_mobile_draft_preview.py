from PIL import Image

from source.ui.app import DraftReviewTab


def test_mobile_review_scales_and_wraps_without_changing_draft(qtbot, tmp_path):
    tab = DraftReviewTab()
    qtbot.addWidget(tab)
    tab.resize(1250, 680)
    tab.show()
    Image.new("RGB", (1800, 900), "red").save(tmp_path / "photo.png")
    draft = tmp_path / "draft.md"
    text = ("# 시장 방문 안내\n\n" + "시장 장날과 주차 안내입니다. " * 18 +
            "\n\n![시장](photo.png)\n\n| 구분 | 안내 |\n|---|---|\n| 장날 | 2일, 7일 |\n")
    draft.write_text(text, encoding="utf-8")
    tab.open_draft(object(), draft)
    preview = tab.preview
    doc = preview.document()
    assert tab.mobile_width.value() == 390
    assert doc.defaultFont().pixelSize() == 15
    lines = {}
    for width in (390, 320, 430):
        tab.mobile_width.setValue(width)
        qtbot.waitUntil(lambda: preview.viewport().width() == width)
        assert preview.horizontalScrollBar().maximum() == 0
        lines[width] = doc.findBlockByNumber(1).layout().lineCount()
        image = doc.findBlockByNumber(2)
        rect = doc.documentLayout().blockBoundingRect(image)
        assert abs(rect.height() - (width - 40) / 2) <= 2
    assert lines[320] > lines[430]
    assert tab.text_edit.toPlainText() == draft.read_text(encoding="utf-8")
    tab.text_edit.append("새 문단")
    assert "새 문단" in preview.toPlainText()
    assert draft.read_text(encoding="utf-8") == text
