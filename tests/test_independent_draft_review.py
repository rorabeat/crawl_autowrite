import json
from pathlib import Path
import threading
from unittest.mock import Mock

import pytest

from source.core import pipeline


TITLE = "# 블로그 초안"
LINK = "https://naver.me/sample?one=1&two=2"
NOTICE = pipeline._CONNECT_DISCLOSURES["shopping"]
CITATION = "https://example.org/source"
ORIGINAL = f"{TITLE}\n\n문장은 흐름이 흐름이 어색해요.\n\n[공식 출처]({CITATION})\n"
FINDINGS = ["첫 문단의 중복 표현을 정리했습니다."]


def respond(args, options, response):
    if "--output-schema" in args:
        response_path = Path(args[args.index("--output-last-message") + 1])
        response_path.write_text(json.dumps(response, ensure_ascii=False), encoding="utf-8")
    else:
        capture = options["on_diagnostic_line"]
        capture("PRIVATE_STDERR", True)
        capture(json.dumps({"type": "result", "is_error": False, "structured_output": response},
                           ensure_ascii=False), False)


@pytest.fixture
def work(tmp_path, monkeypatch):
    work_dir = tmp_path / "writer"
    work_dir.mkdir()
    monkeypatch.setattr(pipeline, "_resolve_work_dir", lambda keyword: work_dir)
    monkeypatch.setattr(pipeline, "_resolve_agents_md_content", lambda context: "PRIVATE_AUTHOR_INSTRUCTIONS")
    monkeypatch.setattr(pipeline.config, "PUBLISH_LOG_DIR", tmp_path / "log")
    return work_dir


@pytest.mark.parametrize(("backend", "model"), [("codex", "gpt-6.2-sol"), ("claude", "claude-sonnet-4-6")])
def test_review_gets_postprocessed_article_and_human_gets_the_edit(work, tmp_path, monkeypatch, backend, model, caplog):
    draft = work / "블로그 초안.md"
    image = tmp_path / "attached.png"
    image.write_bytes(b"image")
    source = work / "blog" / "source.txt"
    source.parent.mkdir()
    source.write_text("PRIVATE_CRAWLER_TEXT", encoding="utf-8")
    context = pipeline.PipelineContext(
        keyword="블로그 초안", reuse_work_dir=work, ai_model=f"{backend}:{model}", review_draft=True,
        connect_affiliate_links={LINK: "shopping"},
    )
    images = pipeline.config.images_dir(work)
    images.mkdir()
    (images / image.name).write_bytes(image.read_bytes())
    observed = []

    def run(args, **options):
        assert args[args.index("--model") + 1] == model
        if "--ephemeral" not in args and "--safe-mode" not in args:
            draft.write_text(ORIGINAL, encoding="utf-8")
            observed.append("author")
            return 0
        observed.append("reviewer")
        assert options["cwd"] != work and not options["cwd"].is_relative_to(work)
        assert not (options["cwd"] / "AGENTS.md").exists()
        assert "--resume" not in args and "--continue" not in args
        assert "--image" not in args
        assert pipeline.draft_review_blocked(draft, work)
        assert pipeline.load_resume_checkpoint(context) is None
        prompt = options["input_text"]
        assert "'#태그'는 해시태그이고 '# 제목'과 구분" in prompt
        article = json.loads(prompt.rsplit("\n", 1)[1])["draft_markdown"]
        assert article == draft.read_text(encoding="utf-8")
        assert all(value in article for value in (LINK, NOTICE, CITATION, image.name))
        assert "PRIVATE_AUTHOR_INSTRUCTIONS" not in prompt and "PRIVATE_CRAWLER_TEXT" not in prompt
        if backend == "codex":
            assert "--ignore-user-config" in args and "read-only" in args
            assert 'model_reasoning_effort="low"' in args
            schema_path = Path(args[args.index("--output-schema") + 1])
            assert json.loads(schema_path.read_text(encoding="utf-8")) == pipeline._DRAFT_REVIEW_SCHEMA
        else:
            assert "--no-session-persistence" in args and "--bare" not in args
            assert args[args.index("--tools") + 1] == ""
        respond(args, options, {"findings": FINDINGS, "markdown": article.replace("흐름이 흐름이 ", "흐름이 ")})
        return 0

    def human_review(path):
        observed.append("human")
        assert path == draft and not pipeline.draft_review_blocked(draft, work)
        assert pipeline.load_resume_checkpoint(context) == (work, draft)
        assert "문장은 흐름이 어색해요." in path.read_text(encoding="utf-8")
        return True

    monkeypatch.setattr(pipeline.subprocess_runner, "run", run)
    publish = Mock(return_value=("success", None))
    monkeypatch.setattr(pipeline, "run_publish", publish)
    result = pipeline.run_pipeline(context, on_review=human_review)
    assert result["steps"]["generate"] == {"status": "success"}
    assert result["steps"]["publish"] == {"status": "success"}
    assert observed == ["author", "reviewer", "human"]
    publish.assert_called_once()
    assert "PRIVATE_STDERR" not in caplog.text


@pytest.mark.parametrize("backend", ["codex", "claude"])
@pytest.mark.parametrize("failure", ["format", "image", "link", "hidden", "process", "timeout", "cancel"])
def test_unsuccessful_review_keeps_draft_and_blocks_autopublish_and_retry(work, monkeypatch, failure, backend):
    draft = work / "블로그 초안.md"
    cancel = threading.Event()
    original_bytes = None
    context = pipeline.PipelineContext(
        keyword="블로그 초안", reuse_work_dir=work, use_crawling=False, review_draft=True,
        connect_affiliate_links={LINK: "shopping"}, ai_model=f"{backend}:test-model",
    )

    def run(args, **options):
        nonlocal original_bytes
        if "--ephemeral" not in args and "--safe-mode" not in args:
            draft.write_text(ORIGINAL, encoding="utf-8")
            return 0
        original_bytes = draft.read_bytes()
        article = draft.read_text(encoding="utf-8")
        if failure == "cancel":
            cancel.set()
        if failure == "process":
            return 5
        if failure == "timeout":
            return pipeline.subprocess_runner.TIMEOUT_RC
        changed = {
            "image": article + "\n![추가](images/new.jpg)\n",
            "link": article.replace(CITATION, "https://example.org/different"),
            "hidden": article.replace(NOTICE, f"<!--\n{NOTICE}\n-->"),
            "cancel": article.replace("흐름이 흐름이 ", "흐름이 "),
        }
        response = {"markdown": article} if failure == "format" else {"findings": FINDINGS, "markdown": changed[failure]}
        respond(args, options, response)
        return 0

    human = Mock(side_effect=AssertionError("the human must only see a completed review"))
    browser_profile = Mock(side_effect=AssertionError("blocked draft must never reach Chrome"))
    monkeypatch.setattr(pipeline.subprocess_runner, "run", run)
    monkeypatch.setattr(pipeline.config, "publish_profile", browser_profile)
    result = pipeline.run_pipeline(context, cancel_event=cancel, on_review=human)

    assert draft.read_bytes() == original_bytes
    assert result["steps"]["generate"]["status"] == ("canceled" if failure == "cancel" else "failed")
    assert result["steps"]["publish"]["status"] == ("canceled" if failure == "cancel" else "skipped")
    if failure != "cancel":
        assert "AI 초안 독립 검토" in result["steps"]["generate"]["error"]
    pipeline.save_resume_checkpoint(context, draft)
    assert pipeline.load_resume_checkpoint(context) is None
    assert pipeline.run_publish(draft, work) == ("failed", pipeline.DRAFT_REVIEW_BLOCKED)
    assert pipeline.retry_publish(work)["steps"]["publish"]["status"] == "failed"
    human.assert_not_called()
    browser_profile.assert_not_called()


def test_review_retries_windows_access_violation_once(work, monkeypatch):
    draft = work / "글.md"
    draft.write_text(ORIGINAL, encoding="utf-8")
    review_calls = []

    def run(args, **options):
        review_calls.append(args)
        response_path = Path(args[args.index("--output-last-message") + 1])
        assert not response_path.exists()
        if len(review_calls) == 1:
            response_path.write_text("partial result", encoding="utf-8")
            return 0xC0000005
        respond(args, options, {"findings": [], "markdown": ORIGINAL})
        return 0

    monkeypatch.setattr(pipeline.subprocess_runner, "run", run)
    assert pipeline._review_draft(draft, work, "codex", "gpt-6.2-astra", "", None) == ("success", 0)
    assert len(review_calls) == 2


@pytest.mark.parametrize("revised_title", [TITLE, "# 수정된 제목", ""])
def test_review_accepts_hashtags_without_checking_title(revised_title):
    original = ORIGINAL + "\n#태그하나 #태그둘\n#태그셋\n"
    revised = original.replace(TITLE, revised_title, 1)
    findings = FINDINGS if revised != original else []
    assert pipeline._validate_draft_review(
        original, {"findings": findings, "markdown": revised}
    ) == (findings, revised)


def test_hashtag_lines_are_text_and_spaced_headings_are_excluded():
    title = "# 오키나와 여행"
    heading = "## 준비할 것"
    tags = "#오키나와 #가족여행 #렌터카\n#숙소예약"
    prose = pipeline._ConnectBody(f"{title}\n\n본문입니다.\n\n{heading}\n\n{tags}\n").plain_text()
    assert tags in prose
    assert "오키나와 여행" not in prose and "준비할 것" not in prose


@pytest.mark.parametrize("body", [TITLE, f"{TITLE}\n\n#태그하나 #태그둘\n#태그셋\n"])
def test_review_still_requires_body_content(body):
    with pytest.raises(pipeline._DraftReviewError, match="수정 본문"):
        pipeline._validate_draft_review(
            ORIGINAL, {"findings": FINDINGS, "markdown": body}
        )


def test_no_findings_leaves_existing_file_untouched(work, monkeypatch):
    draft = work / "article.md"
    draft.write_bytes(ORIGINAL.replace("\n", "\r\n").encode("utf-8"))
    before = draft.read_bytes(), draft.stat().st_mtime_ns

    def run(args, **options):
        assert "직접 방문·체험 주장을 추가하지 마세요" in options["input_text"]
        respond(args, options, {"findings": [], "markdown": ORIGINAL})
        return 0

    monkeypatch.setattr(pipeline.subprocess_runner, "run", run)
    assert pipeline._review_draft(draft, work, "codex", "gpt-6.2-sol", "style", None) == ("success", 0)
    assert (draft.read_bytes(), draft.stat().st_mtime_ns) == before


@pytest.mark.parametrize("startup_exception", [False, True])
def test_alternate_existing_output_is_blocked_when_writer_changes_it(work, monkeypatch, startup_exception):
    draft = work / "기존 글.md"
    draft.write_text("# 이전\n\n원래 본문입니다.\n", encoding="utf-8")
    context = pipeline.PipelineContext(keyword="다른 제목", reuse_work_dir=work, use_crawling=False)
    context.work_dir = work
    pipeline.save_resume_checkpoint(context, draft)
    assert pipeline.load_resume_checkpoint(context) == (work, draft)

    def run(args, **options):
        assert "--ephemeral" not in args
        draft.write_text(ORIGINAL, encoding="utf-8")
        assert pipeline.load_resume_checkpoint(context) is None
        assert pipeline.run_publish(draft, work) == ("failed", pipeline.DRAFT_REVIEW_BLOCKED)
        if startup_exception:
            raise BrokenPipeError
        return 1

    monkeypatch.setattr(pipeline.subprocess_runner, "run", run)
    assert pipeline.run_generation(context, work, [])[0] == "failed"
    assert draft.read_text(encoding="utf-8") == ORIGINAL
    assert pipeline.load_resume_checkpoint(context) is None
    assert pipeline.run_publish(draft, work) == ("failed", pipeline.DRAFT_REVIEW_BLOCKED)
