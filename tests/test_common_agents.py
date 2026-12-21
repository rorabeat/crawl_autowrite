import pytest

import config
from source.core import pipeline
from source.ui import app


@pytest.fixture
def writing_agents(tmp_path, monkeypatch):
    directory = tmp_path / "agents"
    directory.mkdir()
    default = directory / "AGENTS.md"
    custom = directory / "custom.md"
    common = directory / "common" / "common_agents.md"
    common.parent.mkdir()
    for path, content in ((default, "기본 문체"), (custom, "선택 문체"), (common, "모든 글의 필수 규칙")):
        path.write_text(content, encoding="utf-8")
    monkeypatch.setattr(config, "AGENTS_DIR", directory)
    monkeypatch.setattr(config, "AGENTS_MD_PATH", default)
    return default, custom, common


@pytest.mark.parametrize("selection", ["default", "custom", "missing", "common"])
@pytest.mark.parametrize("model", ["codex:gpt-6.1-sol", "claude:sonnet"])
def test_generation_uses_same_common_rules_in_prompt_and_workdir(writing_agents, tmp_path, monkeypatch, selection, model):
    default, custom, common = writing_agents
    paths = {"default": None, "custom": custom, "missing": custom.with_name("missing.md"), "common": common}
    selected_path = paths[selection]
    selected = custom if selection == "custom" else default
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    article = work_dir / "글.md"
    common.write_text("저장한 새 공통 규칙", encoding="utf-8")
    prompts = []

    def run(_args, *, input_text, **_kwargs):
        prompts.append(input_text)
        effective = (work_dir / "AGENTS.md").read_text(encoding="utf-8")
        assert effective in input_text
        assert effective.count("저장한 새 공통 규칙") == 1
        assert "공통 필수 지침을 우선한다" in effective
        assert effective.endswith(selected.read_text(encoding="utf-8"))
        article.write_text("# 글\n\n본문\n", encoding="utf-8")
        return 0

    monkeypatch.setattr(pipeline.subprocess_runner, "run", run)
    monkeypatch.setattr(pipeline, "_review_draft", lambda *args: ("success", 0))
    context = pipeline.PipelineContext(
        keyword="글", ai_model=model, agents_md_path=str(selected_path) if selected_path else None,
    )
    status, _, _ = pipeline.run_generation(context, work_dir, [])
    assert status == "success"
    assert len(prompts) == 1


def test_common_file_can_be_edited_and_is_applied_without_selecting_it(writing_agents, qtbot):
    _, custom, common = writing_agents
    choices = app.QComboBox()
    qtbot.addWidget(choices)
    app._populate_agents_md_combo(choices, str(custom))
    assert choices.currentData() == str(custom)
    assert choices.findData(str(common)) == -1

    editor = app.AgentsEditorTab()
    qtbot.addWidget(editor)
    index = editor.agents_file_combo.findData(str(common))
    assert index >= 0
    editor.agents_file_combo.setCurrentIndex(index)
    editor.text_edit.setPlainText("편집한 공통 규칙")
    editor._on_save()
    assert "편집한 공통 규칙" in pipeline._resolve_agents_md_content(pipeline.PipelineContext(keyword="글"))
