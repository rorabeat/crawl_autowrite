import json
import re
import sys
from hashlib import sha256
from io import BytesIO
from threading import Event
from types import SimpleNamespace

import config
import pipeline
import pytest
from PIL import Image

from PySide6.QtWidgets import QInputDialog, QMessageBox
from source.NaverAutoWrite.md_parser import parse_markdown
from source.ui import app


@pytest.fixture(autouse=True)
def isolate_diagnostic_logs(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PUBLISH_LOG_DIR", tmp_path / "log")


def test_attached_images_require_local_image_references(tmp_path):
    draft = tmp_path / "draft.md"
    original = (
        "# 제목\n\n"
        "첨부 파일은 사진 (1).png입니다.\n\n"
        "[파일](images/%ED%8C%8C%EC%9D%BC.png)\n\n"
        "![원격](https://example.com/remote.png)\n\n"
        "![다른 폴더](other/folder.png)\n\n"
        "![이미 삽입됨](./images/existing.png)\n"
    )
    draft.write_text(original, encoding="utf-8")
    attachments = ["사진 (1).png", "파일.png", "remote.png", "folder.png", "existing.png", "사진 (1).png"]

    assert pipeline._ensure_attached_images_included(draft, attachments) == 4
    assert pipeline._ensure_attached_images_included(draft, attachments) == 0
    assert draft.read_text(encoding="utf-8").startswith(original)
    assert [image.path for image in parse_markdown(str(draft)).images if image.is_local][-4:] == [
        "images/사진 (1).png", "images/파일.png", "images/remote.png", "images/folder.png",
    ]


@pytest.fixture
def presets(tmp_path, monkeypatch):
    directory = tmp_path / "image_prompts"
    directory.mkdir()
    monkeypatch.setattr(config, "IMAGE_PROMPTS_DIR", directory)
    default = directory / config.IMAGE_PROMPT_DEFAULT_NAME
    default.write_text("## 글과 함께 생성\n\n기본 글 이미지\n\n## 이미지만 생성\n\n기본 단독 이미지", encoding="utf-8")
    return directory, default


def test_image_prompts_are_used_in_both_paths_with_runtime_rules(presets):
    directory, default = presets
    context = pipeline.PipelineContext(keyword="주제", image_gen_count=3, generate_images=True)
    inline = pipeline._build_inline_image_instruction(context, "codex")
    standalone = pipeline._build_image_generation_prompt(context, "완성된 글", "본문.md")
    assert "기본 글 이미지" in inline and "기본 단독 이미지" not in inline
    assert "기본 단독 이미지" in standalone and "기본 글 이미지" not in standalone

    custom = directory / "일러스트.md"
    custom.write_text("수채화 질감\n푸른색 중심", encoding="utf-8")
    context.image_prompt_name = custom.name
    inline = pipeline._build_inline_image_instruction(context, "codex")
    standalone = pipeline._build_image_generation_prompt(context, "완성된 글", "본문.md")
    for prompt in (inline, standalone):
        assert "수채화 질감\n푸른색 중심" in prompt
        assert "정확히 3장" in prompt
        assert "images/파일명" in prompt
        assert "image_generation_error.txt" in prompt
        assert "이미지가 한 장도 없으면 글을 완료로 보고하지 마" in prompt
        assert "$imagegen" in prompt
        assert "기본 글 이미지" not in prompt and "기본 단독 이미지" not in prompt
    assert "본문.md" in standalone and "완성된 글" in standalone
    claude = pipeline._build_inline_image_instruction(context, "claude")
    assert "[IMAGE 1]" in claude and "수채화 질감" not in claude and "$imagegen" not in claude

    custom.unlink()
    assert "기본 글 이미지" in pipeline._build_inline_image_instruction(context, "codex")
    default.write_text("새로 저장한 기본 프롬프트", encoding="utf-8")
    assert "새로 저장한 기본 프롬프트" in pipeline._build_image_generation_prompt(context, "", None)


def test_image_prompt_editor_and_selection(presets, qtbot, monkeypatch, tmp_path):
    directory, default = presets
    monkeypatch.setattr(config, "INPUT_DEFAULTS_JSON_PATH", tmp_path / "input.json")
    editor = app.AgentsEditorTab(image_prompts=True)
    qtbot.addWidget(editor)
    assert editor.agents_file_combo.currentText() == f"기본값 ({default.name})"
    assert "기본 글 이미지" in editor.text_edit.toPlainText()

    monkeypatch.setattr(QInputDialog, "getText", lambda *_args: ("포스터", True))
    editor.new_button.click()
    custom = directory / "포스터.md"
    assert custom.read_text(encoding="utf-8") == ""
    editor.text_edit.setPlainText("포스터용 일러스트를 그려줘.")
    editor.save_button.click()
    editor.text_edit.insertPlainText("저장하지 않음")
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.No)
    editor.agents_file_combo.setCurrentIndex(0)
    assert editor.agents_file_combo.currentText() == custom.name
    editor.cancel_button.click()
    assert editor.text_edit.toPlainText() == custom.read_text(encoding="utf-8")
    assert custom not in config.list_agents_md_files()

    input_tab = app.InputTab()
    qtbot.addWidget(input_tab)
    input_tab.image_prompt_combo.setCurrentIndex(input_tab.image_prompt_combo.findData(custom.name))
    context = input_tab.to_pipeline_context()
    assert context.image_prompt_name == custom.name
    assert pipeline.load_input_defaults().image_prompt_name == custom.name
    codex_index = input_tab.ai_model_combo.currentIndex()
    input_tab.ai_model_combo.setCurrentIndex(input_tab.ai_model_combo.findData("claude:sonnet"))
    assert not input_tab.image_prompt_combo.isEnabled()
    input_tab.ai_model_combo.setCurrentIndex(codex_index)
    assert input_tab.image_prompt_combo.isEnabled()
    assert input_tab.image_prompt_combo.currentData() == custom.name

    editor_dialog = app.TaskEditDialog()
    qtbot.addWidget(editor_dialog)
    assert editor_dialog.get_task_item().image_prompt_name == custom.name
    bulk = app.BulkQueueEditDialog(context, 2)
    qtbot.addWidget(bulk)
    assert bulk.apply_to(pipeline.PipelineContext(keyword="다른 주제")).image_prompt_name == custom.name


def test_general_task_remembers_both_prompt_choices(presets, qtbot, monkeypatch, tmp_path):
    directory, _ = presets
    image_prompt = directory / "포스터.md"
    image_prompt.write_text("포스터", encoding="utf-8")
    agents_md = tmp_path / "custom.md"
    agents_md.write_text("작성 지침", encoding="utf-8")
    monkeypatch.setattr(config, "list_agents_md_files", lambda: [agents_md])
    monkeypatch.setattr(config, "INPUT_DEFAULTS_JSON_PATH", tmp_path / "input.json")

    input_tab = app.InputTab()
    qtbot.addWidget(input_tab)
    dialog = app.TaskEditDialog()
    qtbot.addWidget(dialog)
    dialog.label_edit.setText("새 작업")
    dialog.image_prompt_combo.setCurrentIndex(dialog.image_prompt_combo.findData(image_prompt.name))
    dialog.agents_md_combo.setCurrentIndex(dialog.agents_md_combo.findData(str(agents_md)))
    dialog._on_accept()

    input_tab.review_draft_checkbox.setChecked(True)
    reopened = app.TaskEditDialog()
    qtbot.addWidget(reopened)
    assert reopened.image_prompt_combo.currentData() == image_prompt.name
    assert reopened.agents_md_combo.currentData() == str(agents_md)
    reopened.image_prompt_combo.setCurrentIndex(0)
    reopened.agents_md_combo.setCurrentIndex(0)
    reopened.reject()
    defaults = pipeline.load_input_defaults()
    assert defaults.image_prompt_name == image_prompt.name
    assert defaults.agents_md_path == str(agents_md)


def test_custom_prompt_reaches_the_codex_runner(presets, tmp_path, monkeypatch):
    directory, _ = presets
    custom = directory / "그래픽.md"
    custom.write_text("그래픽 포스터 스타일", encoding="utf-8")
    captured = []
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    article = work_dir / "글.md"

    def run(_args, *, input_text, **_kwargs):
        captured.append(input_text)
        article.write_text("# 글\\n\\n본문", encoding="utf-8")
        return 0

    monkeypatch.setattr(pipeline.subprocess_runner, "run", run)
    monkeypatch.setattr(pipeline, "_review_draft", lambda *args: ("success", 0))
    context = pipeline.PipelineContext(
        keyword="글", generate_images=True, ai_model="codex:gpt-5.6-luna", image_prompt_name=custom.name
    )
    pipeline.run_generation(context, work_dir, [])
    pipeline.run_image_generation(context, work_dir, article)

    assert len(captured) == 2
    assert all("그래픽 포스터 스타일" in prompt for prompt in captured)
    assert all(config.IMAGE_GENERATION_MODEL in prompt and "low" in prompt for prompt in captured)


@pytest.mark.parametrize("standalone", [False, True])
@pytest.mark.parametrize("model,preset", [("codex:gpt-6.1-sol", None),
                                         ("claude:sonnet", None)])
def test_reference_images_crop_original_and_ignore_untracked_images(standalone, model, preset, tmp_path, monkeypatch):
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    draft = work_dir / "글.md"
    article = "# 글\n\n첫 문단.\n\n사진이 필요한 문단.\n\n마지막 문단.\n"
    if standalone:
        (work_dir / "images").mkdir()
        (work_dir / "images" / "existing.png").touch()
        draft.write_text(article + "\n![이전 초안 이미지](images/existing.png)\n", encoding="utf-8")
    photo = Image.new("RGB", (120, 40), "red")
    photo.paste("lime", (40, 0, 80, 40))
    exif = Image.Exif()
    exif[274] = 6
    original = BytesIO()
    photo.save(original, "PNG", exif=exif)
    original_bytes = original.getvalue()

    def run(_args, *, input_text, **_kwargs):
        assert "$imagegen" not in input_text
        manifest = work_dir / re.search(r"output/image-references-[0-9a-f]+\.json", input_text)[0]
        manifest.write_text(json.dumps({"images": [
            {"subject": "동네 공원", "source_page_url": "https://park.example/visit",
             "image_url": "https://cdn.example/original.png", "after": "사진이 필요한 문단.", "alt": "공원"},
            {"subject": "가짜 첨부", "attachment": "../원본.png"},
        ], "missing": ["전망대 사진 확인 실패"]}, ensure_ascii=False), encoding="utf-8")
        (work_dir / "images" / "generated-rogue.png").write_bytes(original_bytes)
        if not standalone:
            draft.write_text(article + "\n![가짜](images/generated-rogue.png)\n", encoding="utf-8")
        return 0

    seen_urls = []

    def read(_self, url, *, image=False, referer=None):
        seen_urls.append((url, image, referer))
        return SimpleNamespace(url=url, data=original_bytes if image else
                               b'<picture><source srcset="https://cdn.example/original.png 120w"></picture>')

    monkeypatch.setattr(pipeline.subprocess_runner, "run", run)
    monkeypatch.setattr(pipeline, "_review_draft", lambda *args: ("success", 0))
    monkeypatch.setattr(pipeline._PublicReader, "read", read)
    context = pipeline.PipelineContext(
        keyword="글", generate_images=True, image_gen_count=2, ai_model=model, image_prompt_name=preset,
    )
    if standalone:
        status, images = pipeline.run_image_generation(context, work_dir, draft)
    else:
        status, _, images = pipeline.run_generation(context, work_dir, [])

    assert status == "success"
    (result,) = images
    with Image.open(result) as image:
        assert image.size == (40, 40)
        assert image.getpixel((10, 10))[1] >= 250
        assert image.getpixel((10, 10))[0] <= 5
    assert seen_urls == [
        ("https://park.example/visit", False, None),
        ("https://cdn.example/original.png", True, "https://park.example/"),
    ]
    text = draft.read_text(encoding="utf-8")
    assert f"사진이 필요한 문단.\n\n![공원](images/{result.name})\n\n마지막 문단." in text
    assert "generated-rogue.png" not in text
    if standalone:
        assert text.endswith("![이전 초안 이미지](images/existing.png)\n")
    (report_path,) = (work_dir / "output").glob("image-reference-results-*.json")
    (saved,) = json.loads(report_path.read_text(encoding="utf-8"))["images"]
    assert saved["source_sha256"] == sha256(original_bytes).hexdigest()
    assert saved["source_dimensions"] == [40, 120]
    assert saved["output"] == f"images/{result.name}"
    missing = (work_dir / "output" / "image_generation_error.txt").read_text(encoding="utf-8")
    assert "1/2장" in missing and "전망대 사진 확인 실패" in missing and "확인된 사용자 첨부 파일이 아닙니다" in missing


@pytest.mark.parametrize("standalone", [False, True])
def test_real_preset_inserts_only_distinct_ai_results(standalone, tmp_path, monkeypatch):
    image_dir = tmp_path / "images"
    image_dir.mkdir()
    draft = tmp_path / "글.md"
    article = "# 글\n\n해변에서 보는 광안대교.\n\n드론 공연 안내.\n"
    attempts = []
    if standalone:
        draft.write_text(article, encoding="utf-8")

    def run(_args, *, input_text, **_kwargs):
        attempts.append(input_text)
        image_only = standalone or len(attempts) > 1
        assert "$imagegen" in input_text
        assert "referenced_image_paths: [referencePath]" in input_text
        assert input_text.count("글의 핵심 장면을 먼저 정하고") == 1
        assert input_text.count("상업적 변형과 게시가 허용된") == 1
        inline_guidance = "글을 작성하면서 각 이미지의 대상과 연결되는 문단을 정한다."
        standalone_guidance = "완성된 글에서 각 이미지의 대상과 연결되는 기존 문단을 배치 위치로 지정한다."
        assert (standalone_guidance in input_text) is image_only
        assert (inline_guidance in input_text) is not image_only
        assert config.IMAGE_PROMPT_TASK_MARKER not in input_text
        assert "글만으로 대신하지 말고" not in input_text
        assert "1:1로 크롭" not in input_text
        manifest = tmp_path / re.search(r"output/image-references-[0-9a-f]+\.json", input_text)[0]
        input_dir = manifest.with_name(f"{manifest.stem}-inputs")
        input_dir.mkdir()
        Image.new("RGB", (16, 16), "green").save(input_dir / "reference-1.png")
        filenames = [f"ai-{manifest.stem}-{i}.png" for i in range(1, 6)]
        for name, color in zip(filenames, ("blue", "blue", "red", "green", "purple")):
            Image.new("RGB", (16, 16), color).save(image_dir / name)
        Image.new("RGB", (16, 16), "green").save(image_dir / "검색원본.png")
        reference = {
            "reference_file": "reference-1.png", "author": "촬영자", "license": "CC0",
            "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
            "source_page_url": "https://example.com/beach",
            "public_credit_required": False,
        }
        manifest.write_text(json.dumps({"images": [
            {"file": "검색원본.png"},
            {"file": filenames[3], **reference},
            {"file": filenames[4], **{**reference, "public_credit_required": True}},
            {"file": filenames[0], "alt": "광안대교", "after": "해변에서 보는 광안대교.",
             **reference},
            {"file": filenames[1], "alt": "중복"},
            {"file": filenames[2], "alt": "드론", "after": "드론 공연 안내.",
             **reference},
        ], "missing": ["교통 문단과 직접 연결되는 장면 없음"]}, ensure_ascii=False), encoding="utf-8")
        if not image_only:
            draft.write_text(article + "\n![원본](https://example.com/original.png)\n", encoding="utf-8")
        return 0

    monkeypatch.setattr(pipeline.subprocess_runner, "run", run)
    monkeypatch.setattr(pipeline, "_review_draft", lambda *args: pytest.fail("수량 미달 초안이 검토 단계에 도달했습니다."))
    context = pipeline.PipelineContext(
        keyword="광안리", generate_images=True, image_gen_count=3, image_prompt_name=config.IMAGE_PROMPT_REAL_NAME,
        ai_model="codex:gpt-6.1-sol", search_images=True, search_images_timing="after",
    )
    if standalone:
        status, images = pipeline.run_image_generation(context, tmp_path, draft)
    else:
        status, _, images = pipeline.run_generation(context, tmp_path, [])
    assert status == "failed" and len(attempts) == 3
    first, second = images
    assert first.name.endswith("-1.png") and second.name.endswith("-3.png")
    result = draft.read_text(encoding="utf-8")
    assert f"해변에서 보는 광안대교.\n\n![AI 재가공 이미지 광안대교](images/{first.name})" in result
    assert f"드론 공연 안내.\n\n![AI 재가공 이미지 드론](images/{second.name})" in result
    assert "creativecommons.org" not in result and "example.com/beach" not in result
    assert "검색원본.png" not in result and "original.png" not in result
    assert pipeline._apply_search_images_after(tmp_path, draft, context, status) == "skipped"
    warning = (tmp_path / "output" / "image_generation_error.txt").read_text(encoding="utf-8")
    assert "2/3장" in warning and "픽셀이 같습니다" in warning and "직접 연결되는 장면 없음" in warning
    assert "참고 사진과 결과의 픽셀이 같습니다" in warning
    assert "공개 표시 없이 사용할 수 있는 사진인지 확인되지 않았습니다" in warning


def test_real_preset_keeps_incomplete_draft_out_of_review_when_no_image_is_saved(tmp_path, monkeypatch):
    reason = "이용 조건 미확인: 상업적 게시 및 변형이 허용된 행사 사진을 확보하지 못했습니다."
    saved_log = []
    prompts = []

    def run(_args, *, input_text, **_kwargs):
        prompts.append(input_text)
        assert "다른 본문 문단에서 직접 설명하는 피사체로 검색을 이어간다" in input_text
        manifest = tmp_path / re.search(r"output/image-references-[0-9a-f]+\.json", input_text)[0]
        manifest.write_text(json.dumps({"images": [], "missing": [f"{reason} https://example.com/source"]}),
                            encoding="utf-8")
        if len(prompts) == 1:
            (tmp_path / "글.md").write_text("# 글\n\n방문 동선 안내.\n", encoding="utf-8")
        return 0

    monkeypatch.setattr(pipeline.subprocess_runner, "run", run)
    def review(*args):
        pytest.fail("초안에 이미지가 없으면 검토하지 않습니다.")

    monkeypatch.setattr(pipeline, "_review_draft", review)
    monkeypatch.setattr(pipeline, "_save_diagnostic_log", lambda *args: saved_log.extend(args[3]))
    context = pipeline.PipelineContext(
        keyword="글", work_dir=tmp_path, generate_images=True, image_gen_count=5,
        image_prompt_name=config.IMAGE_PROMPT_REAL_NAME, ai_model="codex:gpt-6-luna",
    )

    status, draft, images = pipeline.run_generation(context, tmp_path, [])
    assert (status, draft, images) == ("failed", tmp_path / "글.md", [])
    assert draft.is_file() and pipeline.draft_review_blocked(draft, tmp_path)
    diagnostic = "\n".join(saved_log)
    assert "AI 이미지 생성 0/5장. 요청한 수량의 이미지를 확보하지 못했습니다." in diagnostic
    assert "https://example.com/source" not in diagnostic


@pytest.mark.parametrize("standalone", [False, True])
def test_real_preset_accepts_labeled_text_image_after_unsuccessful_search(tmp_path, monkeypatch, standalone):
    draft = tmp_path / "글.md"
    article = "# 글\n\n방문 동선 안내.\n"
    if standalone:
        draft.write_text(article, encoding="utf-8")

    def run(_args, *, input_text, **_kwargs):
        assert "본문에서 확인된 정보만 바탕으로 AI 예시 이미지를 생성한다" in input_text
        assert "본문 예시 생성이면 {prompt: description}" in input_text
        manifest = tmp_path / re.search(r"output/image-references-[0-9a-f]+\.json", input_text)[0]
        image_dir = tmp_path / "images"
        bad, good = (f"ai-{manifest.stem}-{number}.png" for number in (1, 2))
        Image.new("RGB", (16, 16), "red").save(image_dir / bad)
        Image.new("RGB", (16, 16), "blue").save(image_dir / good)
        manifest.write_text(json.dumps({"images": [
            {"file": bad, "kind": "text"},
            {"file": good, "kind": "text", "source_unavailable_reason": "이용 조건 미확인",
             "alt": "방문 동선", "after": "방문 동선 안내."},
        ]}, ensure_ascii=False), encoding="utf-8")
        if not standalone:
            draft.write_text(article, encoding="utf-8")
        return 0

    monkeypatch.setattr(pipeline.subprocess_runner, "run", run)
    monkeypatch.setattr(pipeline, "_review_draft", lambda *args: ("success", 0))
    context = pipeline.PipelineContext(
        keyword="글", work_dir=tmp_path, generate_images=True,
        image_prompt_name=config.IMAGE_PROMPT_REAL_NAME, ai_model="codex:gpt-6-luna",
    )
    if standalone:
        status, images = pipeline.run_image_generation(context, tmp_path, draft)
    else:
        status, _, images = pipeline.run_generation(context, tmp_path, [])
    assert status == "success"
    (image,) = images
    assert image.name.endswith("-2.png")
    saved = draft.read_text(encoding="utf-8")
    assert f"![AI 예시 이미지 방문 동선](images/{image.name})" in saved
    assert "AI 예시 이미지 (본문을 바탕으로 생성)" not in saved


def _save_test_examples(work_dir, prompt, scenes):
    manifest = work_dir / re.search(r"output/image-references-[0-9a-f]+\.json", prompt)[0]
    entries = []
    for index, (scene, color) in enumerate(scenes, 1):
        name = f"ai-{manifest.stem}-{index}.png"
        Image.new("RGB", (16, 16), color).save(work_dir / "images" / name)
        entries.append({"file": name, "alt": scene, "after": scene, "kind": "text",
                        "source_unavailable_reason": "공개 사진 이용 조건 미확인"})
    manifest.write_text(json.dumps({"images": entries, "missing": []}, ensure_ascii=False), encoding="utf-8")
    return manifest


@pytest.mark.parametrize("entry", ["inline", "standalone", "image_only"])
def test_real_preset_completes_five_from_only_deficit_requests(tmp_path, monkeypatch, entry):
    draft = tmp_path / "글.md"
    image_dir = tmp_path / "images"
    image_dir.mkdir()
    existing_link = "![이전 사진](images/기존.png)"
    Image.new("RGB", (16, 16), "brown").save(image_dir / "기존.png")
    scenes = [("장면 하나", "blue"), ("장면 둘", "red"), ("장면 셋", "green"),
              ("장면 넷", "purple"), ("장면 다섯", "orange")]
    article = "# 글\n\n" + "\n\n".join(scene for scene, _ in scenes) + f"\n\n{existing_link}\n"
    if entry == "standalone":
        draft.write_text(article, encoding="utf-8")
    prompts, manifests = [], []

    def run(_args, *, input_text, **_kwargs):
        attempt = len(prompts)
        prompts.append(input_text)
        assert f"재가공과 예시를 합쳐 정확히 {(5, 4, 2)[attempt]}장" in input_text
        if attempt == 0 and entry == "inline":
            draft.write_text(article, encoding="utf-8")
        elif attempt:
            accepted = (1, 3)[attempt - 1]
            assert f"확정된 이미지 {accepted}장" in input_text
            assert all(f"AI 예시 이미지 {scene}" in input_text for scene, _ in scenes[:accepted])
            if draft.exists():
                saved = draft.read_text(encoding="utf-8")
                assert f"{scenes[0][0]}\n\n![AI 예시 이미지 {scenes[0][0]}]" in saved
                draft.write_text("이미지 CLI가 실수로 편집한 원고", encoding="utf-8")
            first = image_dir / f"ai-{manifests[0].stem}-1.png"
            if attempt == 1:
                first.unlink()
            else:
                first.write_bytes(b"invalid image")
        batches = [scenes[:1], [("이전 픽셀과 같음", "blue"), *scenes[1:3]], scenes[3:]]
        manifests.append(_save_test_examples(tmp_path, input_text, batches[attempt]))
        return 0

    def review(path, *args):
        saved = path.read_text(encoding="utf-8")
        assert saved.count("![AI 예시 이미지 ") == 5
        assert "AI 예시 이미지 (본문을 바탕으로 생성)" not in saved
        return "success", 0

    monkeypatch.setattr(pipeline.subprocess_runner, "run", run)
    monkeypatch.setattr(pipeline, "_review_draft", review)
    context = pipeline.PipelineContext(
        keyword="글", generate_images=True, image_gen_count=5, image_prompt_name=config.IMAGE_PROMPT_REAL_NAME,
        ai_model="codex:gpt-6-luna",
    )
    if entry == "inline":
        status, _, images = pipeline.run_generation(context, tmp_path, [])
    else:
        status, images = pipeline.run_image_generation(context, tmp_path, draft if entry == "standalone" else None)
    assert status == "success" and len(images) == 5 and len(set(manifests)) == 3
    with Image.open(images[0]) as restored:
        assert restored.getpixel((0, 0)) == (0, 0, 255)
    assert not (tmp_path / "output" / "image_generation_error.txt").exists()
    if entry == "image_only":
        assert not draft.exists()
        assert all(path.is_file() and path.parent == image_dir for path in images)
        return
    updated = draft.read_text(encoding="utf-8")
    for (scene, _), path in zip(scenes, images):
        assert f"{scene}\n\n![AI 예시 이미지 {scene}](images/{path.name})" in updated
    assert (existing_link in updated) is (entry == "standalone")


@pytest.mark.parametrize("termination", ["exhausted", "canceled", "windows"])
def test_real_preset_retains_partial_draft_without_entering_publish(tmp_path, monkeypatch, termination):
    draft = tmp_path / "글.md"
    cancel = Event()
    prompts = []
    steps_not_reached = lambda *args, **kwargs: pytest.fail("미완성 초안이 검토, 저장 또는 게시에 도달했습니다.")

    def run(_args, *, input_text, **_kwargs):
        prompts.append(input_text)
        if len(prompts) == 1:
            draft.write_text("# 글\n\n시장 입구.\n", encoding="utf-8")
            _save_test_examples(tmp_path, input_text, [("시장 입구.", "blue")])
            return 0
        if termination == "windows":
            return -1073741205  # 0xC000026B
        if termination == "canceled":
            cancel.set()
            return pipeline.subprocess_runner.CANCELED_RC
        _save_test_examples(tmp_path, input_text, [])
        return 0

    monkeypatch.setattr(pipeline.subprocess_runner, "run", run)
    monkeypatch.setattr(pipeline, "_review_draft", steps_not_reached)
    monkeypatch.setattr(pipeline, "run_publish", steps_not_reached)
    monkeypatch.setattr(pipeline, "save_resume_checkpoint", steps_not_reached)
    context = pipeline.PipelineContext(
        keyword="글", reuse_work_dir=tmp_path, review_draft=True, generate_images=True, image_gen_count=5,
        image_prompt_name=config.IMAGE_PROMPT_REAL_NAME, ai_model="codex:gpt-6-luna",
    )
    result = pipeline.run_pipeline(context, cancel_event=cancel, on_review=steps_not_reached)
    steps = result["steps"]
    expected = "canceled" if termination == "canceled" else "failed"
    assert steps["generate"]["status"] == steps["image_gen"]["status"] == expected
    assert steps["publish"]["status"] == ("canceled" if termination == "canceled" else "skipped")
    assert len(prompts) == (3 if termination == "exhausted" else 2)
    assert pipeline.draft_review_blocked(draft, tmp_path)
    assert "![AI 예시 이미지 시장 입구.]" in draft.read_text(encoding="utf-8")
    (partial,) = (tmp_path / "images").glob("ai-*.png")
    assert partial.is_file()
    note = (tmp_path / "output" / "image_generation_error.txt").read_text(encoding="utf-8")
    assert note.startswith("AI 이미지 생성 1/5장.")
    if termination == "exhausted":
        assert "매니페스트에 부족분의 저장 또는 누락 사유가 없습니다." in note
    if termination == "windows":
        assert steps["generate"]["error"] == pipeline.GENERATION_SESSION_SHUTDOWN_ERROR


def test_real_preset_rechecks_images_after_human_review(tmp_path, monkeypatch):
    draft = tmp_path / "글.md"

    def run(_args, *, input_text, **_kwargs):
        draft.write_text("# 글\n\n시장 입구.\n", encoding="utf-8")
        _save_test_examples(tmp_path, input_text, [("시장 입구.", "blue")])
        return 0

    def human_review(path):
        assert path == draft
        assert pipeline.load_resume_checkpoint(context) == (tmp_path, draft)
        (image,) = (tmp_path / "images").glob("ai-*.png")
        image.write_bytes(b"invalid image")
        return True

    def unexpected(*args, **kwargs):
        pytest.fail("손상된 이미지를 포함한 초안은 저장하거나 게시하지 않습니다.")

    monkeypatch.setattr(pipeline.subprocess_runner, "run", run)
    monkeypatch.setattr(pipeline, "_review_draft", lambda *args: ("success", 0))
    monkeypatch.setattr(pipeline, "run_publish", unexpected)
    context = pipeline.PipelineContext(
        keyword="글", reuse_work_dir=tmp_path, review_draft=True, generate_images=True,
        image_prompt_name=config.IMAGE_PROMPT_REAL_NAME, ai_model="codex:gpt-6-luna",
    )
    steps = pipeline.run_pipeline(context, on_review=human_review)["steps"]
    assert steps["generate"]["status"] == steps["image_gen"]["status"] == "failed"
    assert "0/1장" in steps["image_gen"]["error"]
    assert steps["publish"]["status"] == "skipped"
    assert pipeline.draft_review_blocked(draft, tmp_path)
    assert pipeline.load_resume_checkpoint(context) is None
    resumed = pipeline.resume_completed_draft(context, None, None, unexpected)
    assert resumed["steps"]["publish"]["status"] == "skipped"


def test_real_preset_blocks_resume_when_a_checkpoint_image_disappears(tmp_path, monkeypatch):
    draft = tmp_path / "글.md"
    scenes = [(f"장면 {color}", color) for color in ("blue", "red", "green", "purple", "orange")]
    context = pipeline.PipelineContext(
        keyword="글", reuse_work_dir=tmp_path, review_draft=True, generate_images=True, image_gen_count=5,
        image_prompt_name=config.IMAGE_PROMPT_REAL_NAME, ai_model="codex:gpt-6-luna",
    )

    def run(_args, *, input_text, **_kwargs):
        draft.write_text("# 글\n\n" + "\n\n".join(scene for scene, _ in scenes) + "\n", encoding="utf-8")
        _save_test_examples(tmp_path, input_text, scenes)
        return 0

    def defer_review(path):
        pipeline.save_resume_checkpoint(context, path)
        assert pipeline.load_resume_checkpoint(context) == (tmp_path, draft)
        return False

    def unexpected(*args, **kwargs):
        pytest.fail("이미지가 누락된 복원 작업에서 글쓰기, 검토 또는 게시가 실행되었습니다.")

    monkeypatch.setattr(pipeline.subprocess_runner, "run", run)
    monkeypatch.setattr(pipeline, "_review_draft", lambda *args: ("success", 0))
    monkeypatch.setattr(pipeline, "run_publish", unexpected)
    result = pipeline.run_pipeline(context, on_review=defer_review)
    assert result["steps"]["publish"]["status"] == "canceled"
    assert pipeline.load_resume_checkpoint(context) == (tmp_path, draft)

    context.resume_work_dir = tmp_path
    context.image_prompt_name = config.IMAGE_PROMPT_DEFAULT_NAME
    context.image_gen_count = 1  # Legacy recovery can reconstruct the context with defaults.
    pipeline.save_resume_checkpoint(context, draft)
    (next((tmp_path / "images").glob("ai-*.png"))).unlink()
    monkeypatch.setattr(pipeline.subprocess_runner, "run", unexpected)
    assert pipeline.load_resume_checkpoint(context) is None
    result = pipeline.resume_completed_draft(context, None, None, unexpected)
    assert result["resumed"] is True
    assert result["steps"]["image_gen"]["status"] == "failed"
    assert "4/5장" in result["steps"]["image_gen"]["error"]
    assert result["steps"]["publish"]["status"] == "skipped"


def test_default_preset_retries_with_one_text_image_before_completing_draft(tmp_path, monkeypatch):
    draft = tmp_path / "글.md"
    prompts = []

    def run(_args, *, input_text, **_kwargs):
        prompts.append(input_text)
        manifest = tmp_path / re.search(r"output/image-references-[0-9a-f]+\.json", input_text)[0]
        if len(prompts) == 1:
            draft.write_text("# 글\n\n방문 동선 안내.\n", encoding="utf-8")
            manifest.write_text('{"images":[]}', encoding="utf-8")
        else:
            assert "재가공과 예시를 합쳐 정확히 1장" in input_text
            filename = f"ai-{manifest.stem}-1.png"
            Image.new("RGB", (16, 16), "blue").save(tmp_path / "images" / filename)
            manifest.write_text(json.dumps({"images": [{
                "file": filename, "kind": "text", "source_unavailable_reason": "원본 없음",
                "after": "방문 동선 안내.",
            }]}), encoding="utf-8")
        return 0

    def review(path, *args):
        saved = path.read_text(encoding="utf-8")
        assert "![AI 예시 이미지]" in saved
        assert "AI 예시 이미지 (본문을 바탕으로 생성)" not in saved
        return "success", 0

    monkeypatch.setattr(pipeline.subprocess_runner, "run", run)
    monkeypatch.setattr(pipeline, "_review_draft", review)
    context = pipeline.PipelineContext(keyword="글", generate_images=True, ai_model="codex:gpt-6.2-sol")
    status, _, images = pipeline.run_generation(context, tmp_path, [])
    assert status == "success" and len(prompts) == 2 and len(images) == 1


def test_reference_candidates_use_only_the_listed_attachment_path(tmp_path, monkeypatch):
    attached = tmp_path / "내 사진.png"
    Image.new("RGB", (80, 40), "blue").save(attached)
    work_dir = tmp_path / "work"
    work_dir.mkdir()

    def run(_args, *, input_text, **_kwargs):
        assert attached.name in input_text
        manifest = work_dir / re.search(r"output/image-references-[0-9a-f]+\.json", input_text)[0]
        manifest.write_text(json.dumps({"images": [{"attachment": attached.name}], "missing": []}), encoding="utf-8")
        return 0

    monkeypatch.setattr(pipeline.subprocess_runner, "run", run)
    context = pipeline.PipelineContext(keyword="글", generate_images=True, image_paths=[str(attached)])
    status, (image,) = pipeline.run_image_generation(context, work_dir, None)
    assert status == "success"
    assert image.parent == work_dir / "images"
    assert image.read_bytes() != attached.read_bytes()


def test_reused_reference_candidates_only_include_recorded_attachments(tmp_path):
    work_dir = tmp_path / "saved"
    images_dir = work_dir / "images"
    images_dir.mkdir(parents=True)
    (work_dir / "output").mkdir()
    attached = images_dir / "사진.png"
    rogue = images_dir / "generated-01.png"
    pipeline.remember_reference_attachments(work_dir, [str(attached)])
    context = pipeline.PipelineContext(keyword="글", reuse_work_dir=work_dir, image_paths=[str(rogue), str(attached)])
    assert pipeline._reference_attachments(context) == {attached.name: attached}


def test_reused_draft_does_not_add_old_ai_images_or_refresh_attachment_allowlist(tmp_path, monkeypatch):
    work_dir = tmp_path / "saved"
    images_dir = work_dir / "images"
    images_dir.mkdir(parents=True)
    (work_dir / "output").mkdir()
    attached = images_dir / "사진.png"
    rogue = images_dir / "generated-ai.png"
    for path in [attached, rogue]:
        Image.new("RGB", (60, 40), "blue").save(path)
    pipeline.remember_reference_attachments(work_dir, [str(attached)])
    draft = work_dir / "글.md"

    def run(_args, *, input_text, **_kwargs):
        assert rogue.name not in input_text
        manifest = work_dir / re.search(r"output/image-references-[0-9a-f]+\.json", input_text)[0]
        pipeline.remember_reference_attachments(work_dir, [str(rogue)])
        manifest.write_text(json.dumps({"images": [{"attachment": rogue.name}]}), encoding="utf-8")
        draft.write_text(f"# 글\n\n![기존 AI](images/{rogue.name})", encoding="utf-8")
        return 0

    monkeypatch.setattr(pipeline.subprocess_runner, "run", run)
    monkeypatch.setattr(pipeline, "_review_draft", lambda *args: ("success", 0))
    context = pipeline.PipelineContext(
        keyword="글", reuse_work_dir=work_dir, image_paths=[str(rogue), str(attached)], generate_images=True,
    )
    status, _, images = pipeline.run_generation(context, work_dir, [])
    assert status == "success" and images == []
    assert rogue.exists()
    assert [image.path for image in parse_markdown(str(draft)).images] == [f"images/{attached.name}"]


def test_reference_url_must_be_linked_from_source_page():
    page = b'<img data-src="/full/image.jpg"><meta property="og:image" content="//cdn.example/hero.jpg">'
    assert pipeline.image_fetch.source_page_links_photo("https://park.example/index", page, "https://park.example/full/image.jpg")
    assert pipeline.image_fetch.source_page_links_photo("https://park.example/index", page, "https://cdn.example/hero.jpg")
    assert not pipeline.image_fetch.source_page_links_photo("https://park.example/index", page, "https://other.example/image.jpg")


def test_frozen_app_seeds_default_without_overwriting_user_file(tmp_path, monkeypatch):
    installed = tmp_path / "install" / "agents" / "image_prompts"
    bundled = tmp_path / "bundle"
    asset = bundled / "agents" / "image_prompts" / config.IMAGE_PROMPT_DEFAULT_NAME
    asset.parent.mkdir(parents=True)
    asset.write_text("번들 기본값", encoding="utf-8")
    monkeypatch.setattr(sys, "_MEIPASS", str(bundled), raising=False)
    monkeypatch.setattr(config, "IMAGE_PROMPTS_DIR", installed)

    default = config.image_prompt_default_path()
    assert default.parent == installed
    assert default.read_text(encoding="utf-8") == "번들 기본값"
    default.write_text("사용자 수정", encoding="utf-8")
    assert config.image_prompt_default_path().read_text(encoding="utf-8") == "사용자 수정"


def test_selected_image_prompt_survives_queue_restore(presets, tmp_path, monkeypatch, qtbot):
    monkeypatch.setattr(config, "QUEUE_STATE_JSON_PATH", tmp_path / "queue.json")
    monkeypatch.setattr(config, "POST_RESULT_ROOT", tmp_path / "results")
    queue = app.JobQueueManager()
    context = pipeline.PipelineContext(keyword="이미지", image_prompt_name="포스터.md")
    queue.enqueue(context, context.keyword, auto_start=False)

    restored = app.JobQueueManager()
    restored.restore()
    assert restored.pending_jobs()[0].context.image_prompt_name == "포스터.md"
    assert pipeline.TaskItem("legacy", "legacy", "legacy").to_pipeline_context().image_prompt_name is None
