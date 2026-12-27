import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from PySide6.QtWidgets import QMessageBox

from source.core import pipeline
from source.ui.app import JobQueueManager, MultiTaskTab, PipelineWorker, TaskManager


def make_draft(root, folder='work'):
    work_dir = root / folder
    work_dir.mkdir(parents=True)
    (work_dir / 'AGENTS.md').write_text('instructions', encoding='utf-8')
    draft = work_dir / 'article.md'
    draft.write_text('# article', encoding='utf-8')
    ctx = pipeline.PipelineContext(keyword='article', work_dir=work_dir)
    pipeline.save_resume_checkpoint(ctx, draft)
    return ctx, draft


def test_session_shutdown_preserves_queue_until_explicit_resume(tmp_path, monkeypatch, qtbot):
    monkeypatch.setattr(pipeline.config, 'QUEUE_STATE_JSON_PATH', tmp_path / 'queue.json')
    monkeypatch.setattr(pipeline.config, 'POST_RESULT_ROOT', tmp_path / 'results')
    monkeypatch.setattr(pipeline.config, '_WORK_ROOT', tmp_path)
    queue = JobQueueManager()
    interrupted = tmp_path / 'interrupted'
    original = interrupted / 'first.md'
    blog = pipeline.config.blog_dir(interrupted)
    images = pipeline.config.images_dir(interrupted)
    blog.mkdir(parents=True)
    images.mkdir()
    original.write_text('# Interrupted draft', encoding='utf-8')
    (blog / 'source.txt').write_text('reused crawl', encoding='utf-8')
    attached = images / 'input.jpg'
    attached.write_bytes(b'input image')
    (images / 'unfinished.png').write_bytes(b'partial generated image')
    context = pipeline.PipelineContext(keyword='first', work_dir=interrupted,
                                       reuse_work_dir=interrupted, image_paths=[str(attached)])
    first = queue.enqueue(context, 'first', auto_start=False)
    second = queue.enqueue(pipeline.PipelineContext(keyword='second'), 'second', auto_start=False)
    queue._current = queue._pending.pop(0)
    failure = {'steps': {'generate': {'status': 'failed', 'error': pipeline.GENERATION_SESSION_SHUTDOWN_ERROR}}}
    queue._on_worker_finished(first.job_id, failure)
    assert queue.current_job() is None
    assert queue.pending_jobs() == [first, second]
    assert first.context.resume_work_dir == interrupted

    third = queue.enqueue(pipeline.PipelineContext(keyword='third'), 'third')
    assert queue.current_job() is None
    assert queue.pending_jobs() == [first, second, third]
    restored = JobQueueManager()
    restored.restore()
    assert [job.label for job in restored.pending_jobs()] == ['first', 'second', 'third']

    start_worker = MagicMock()
    monkeypatch.setattr('source.ui.app.PipelineWorker', start_worker)
    queue.start_pending()
    assert queue.current_job() is first
    assert queue.pending_jobs() == [second, third]
    start_worker.return_value.start.assert_called_once()

    def generate(context, work_dir, blog_txts, **kwargs):
        assert work_dir != interrupted
        assert context.resume_work_dir == work_dir
        (source,) = blog_txts
        assert source.read_text(encoding='utf-8') == 'reused crawl'
        (image,) = context.image_paths
        assert Path(image).read_bytes() == b'input image'
        (work_dir / original.name).write_text('# Fresh retry', encoding='utf-8')
        return 'failed', work_dir / original.name, []

    monkeypatch.setattr(pipeline, 'run_generation', generate)
    monkeypatch.setattr(pipeline, 'run_crawling', MagicMock(side_effect=AssertionError('reuse cached crawl')))
    monkeypatch.setattr(pipeline, 'run_publish', MagicMock(side_effect=AssertionError('partial draft must not publish')))
    worker = PipelineWorker(first.context)
    finished = MagicMock()
    worker.finished_signal.connect(finished)
    worker.run()
    assert original.read_text(encoding='utf-8') == '# Interrupted draft'
    assert finished.call_args.args[0]['steps']['crawl'] == {'status': 'reused'}
    assert finished.call_args.args[0]['steps']['publish'] == {'status': 'skipped'}
    pipeline.run_crawling.assert_not_called()
    pipeline.run_publish.assert_not_called()


def test_missing_restored_draft_can_start_after_running_job_finishes(tmp_path, monkeypatch, qtbot):
    monkeypatch.setattr(pipeline.config, 'QUEUE_STATE_JSON_PATH', tmp_path / 'queue.json')
    monkeypatch.setattr(pipeline.config, 'POST_RESULT_ROOT', tmp_path / 'results')
    monkeypatch.setattr(pipeline.config, 'TASKS_JSON_PATH', tmp_path / 'tasks.json')
    monkeypatch.setattr(pipeline.config, '_WORK_ROOT', tmp_path)
    monkeypatch.setattr('source.ui.app.PipelineWorker', MagicMock())
    ctx, draft = make_draft(pipeline.config.POST_RESULT_ROOT)
    draft.unlink()
    ctx.resume_only = True
    ctx.reuse_work_dir = draft.parent
    original_queue = JobQueueManager()
    original_queue.enqueue(ctx, 'article', auto_start=False)

    queue = JobQueueManager()
    queue.restore()
    (job,) = queue.pending_jobs()
    assert job.status == '정보 수집부터 재시도'
    assert job.context.use_crawling
    assert job.context.reuse_work_dir is None
    tab = MultiTaskTab(queue, TaskManager())
    qtbot.addWidget(tab)
    assert tab.start_pending_button.isEnabled()

    other = queue.enqueue(pipeline.PipelineContext(keyword='other'), 'other', auto_start=False)
    assert queue.move_pending(other.job_id, -1)
    queue.start_pending()
    assert queue.current_job() is other
    assert not tab.start_pending_button.isEnabled()
    queue._on_worker_finished(other.job_id, {'steps': {'publish': {'status': 'success'}}})
    assert queue.current_job() is job


def test_legacy_failure_import_and_unknown_save_resolution(tmp_path, monkeypatch, qtbot):
    monkeypatch.setattr(pipeline.config, 'QUEUE_STATE_JSON_PATH', tmp_path / 'queue.json')
    monkeypatch.setattr(pipeline.config, 'POST_RESULT_ROOT', tmp_path / 'results')
    monkeypatch.setattr(pipeline.config, '_WORK_ROOT', tmp_path)
    _, draft = make_draft(pipeline.config.POST_RESULT_ROOT)
    (draft.parent / 'result.json').write_text(json.dumps({
        'steps': {'generate': {'status': 'success'}, 'publish': {'status': 'failed'}}}))
    output = draft.parent / 'output'
    output.mkdir()
    legacy = output / '.save-intent-legacy.json'
    legacy.touch()
    queue = JobQueueManager()
    queue.restore()
    (job,) = queue.pending_jobs()
    assert job.status == '저장 여부 확인 필요'
    assert not queue.open_review(job.job_id)
    queue._paused_for_session_shutdown = True
    assert queue.resolve_save_status(job.job_id, saved=False)
    assert job.status == '정보 수집부터 재시도'
    assert not legacy.exists() and list(output.glob('*.checked-*.json'))
    assert pipeline._save_intents(draft.parent, draft) == []
    assert queue.remove_pending_bulk({job.job_id}) == 1
    restored = JobQueueManager()
    restored.restore()
    assert restored.pending_jobs() == []


def test_publish_markers_block_duplicate_save_before_image_preparation(tmp_path, monkeypatch):
    _, draft = make_draft(tmp_path)
    journal, confirmed, editor = pipeline._publish_markers(draft.parent, draft)
    editor.touch()
    assert pipeline.publish_recovery_state(draft.parent, draft) == 'editor'
    journal.touch()
    assert pipeline.publish_recovery_state(draft.parent, draft) == 'unknown'
    prepare = MagicMock()
    monkeypatch.setattr(pipeline.image_optimizer, 'prepare_publish_images', prepare)
    monkeypatch.setattr(pipeline.config, 'PUBLISH_LOG_DIR', tmp_path / 'log')
    assert pipeline.run_publish(draft, draft.parent)[0] == 'failed'
    pipeline.resolve_publish_uncertainty(draft.parent, draft, saved=True)
    assert confirmed.exists() and pipeline.publish_recovery_state(draft.parent, draft) == 'saved'
    assert pipeline.run_publish(draft, draft.parent) == ('success', None)
    prepare.assert_not_called()


@pytest.mark.parametrize('exists_in_naver', [False, True])
def test_legacy_empty_confirmation_can_be_corrected(tmp_path, monkeypatch, qtbot, exists_in_naver):
    monkeypatch.setattr(pipeline.config, 'QUEUE_STATE_JSON_PATH', tmp_path / 'queue.json')
    monkeypatch.setattr(pipeline.config, 'POST_RESULT_ROOT', tmp_path / 'results')
    monkeypatch.setattr(pipeline.config, '_WORK_ROOT', tmp_path)
    monkeypatch.setattr(pipeline.config, 'PUBLISH_LOG_DIR', tmp_path / 'log')
    ctx, draft = make_draft(pipeline.config.POST_RESULT_ROOT)
    result = {'steps': {'generate': {'status': 'reused'}, 'publish': {'status': 'failed'}}}
    (draft.parent / 'result.json').write_text(json.dumps(result), encoding='utf-8')
    _, confirmed, _ = pipeline._publish_markers(draft.parent, draft)
    confirmed.touch()
    queue = JobQueueManager()
    queue.restore()
    (job,) = queue.pending_jobs()
    assert job.status == '저장 여부 확인 필요'
    assert pipeline.run_publish(draft, draft.parent)[0] == 'failed'

    queue._paused_for_session_shutdown = True
    assert queue.resolve_save_status(job.job_id, saved=exists_in_naver)
    restored = JobQueueManager()
    restored.restore()
    if exists_in_naver:
        assert queue.pending_jobs() == restored.pending_jobs() == []
        assert job.status == '완료'
    else:
        assert not confirmed.exists()
        assert list(draft.parent.glob('.save-confirmed-*.checked-*.json'))
        (retry,) = restored.pending_jobs()
        assert retry.context.checkpoint_id == ctx.checkpoint_id
        assert retry.status == '정보 수집부터 재시도'


def test_approved_draft_moves_to_running_and_can_be_canceled(tmp_path, monkeypatch, qtbot):
    monkeypatch.setattr(pipeline.config, 'QUEUE_STATE_JSON_PATH', tmp_path / 'queue.json')
    monkeypatch.setattr(pipeline.config, 'TASKS_JSON_PATH', tmp_path / 'tasks.json')
    ctx, draft = make_draft(tmp_path)
    queue = JobQueueManager()
    job = queue.enqueue(ctx, 'article', auto_start=False)
    queue._current = queue._pending.pop()
    worker = MagicMock()
    queue._park_for_review(job.job_id, worker, draft)
    tab = MultiTaskTab(queue, TaskManager())
    qtbot.addWidget(tab)
    assert tab.current_list.count() == 0
    assert tab.pending_list.count() == 1

    other = queue.enqueue(pipeline.PipelineContext(keyword='other'), 'other', auto_start=False)
    queue._current = queue._pending.pop()
    queue._worker = MagicMock()
    queue.mark_review_approved(worker)
    assert queue.pending_jobs() == []
    assert queue.running_jobs() == [other, job]
    assert '임시저장 중' in tab.current_list.item(1).text()
    assert tab.pending_list.count() == 0

    tab.current_list.setCurrentRow(1)
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.StandardButton.Yes)
    tab._on_cancel_current()
    worker.cancel.assert_called_once()
    queue._worker.cancel.assert_not_called()
    assert '취소 중' in tab.current_list.item(1).text()
    assert not tab.cancel_current_button.isEnabled()
    queue._on_worker_finished(job.job_id, {'steps': {'publish': {'status': 'canceled'}}})
    assert queue.running_jobs() == [other]
    assert tab.current_list.count() == 1
    assert 'other' in tab.current_list.item(0).text()


@pytest.mark.parametrize('retry_fails', [False, True])
def test_publish_failures_restart_from_crawl_in_fifo_order(tmp_path, monkeypatch, qtbot, retry_fails):
    monkeypatch.setattr(pipeline.config, 'QUEUE_STATE_JSON_PATH', tmp_path / 'queue.json')
    monkeypatch.setattr(pipeline.config, 'POST_RESULT_ROOT', tmp_path / 'results')
    monkeypatch.setattr(pipeline.config, '_WORK_ROOT', tmp_path)
    queue = JobQueueManager()
    events = []

    def crawl(context, work_dir, **kwargs):
        assert not (work_dir / 'post.md').exists()
        (pipeline.config.blog_dir(work_dir)).mkdir()
        (pipeline.config.blog_dir(work_dir) / 'source.txt').write_text(context.keyword)
        events.append(('crawl', context.keyword))
        return 'success'

    def generate(context, work_dir, sources, **kwargs):
        (source,) = sources
        assert source.read_text() == context.keyword
        events.append(('generate', context.keyword))
        draft = work_dir / 'post.md'
        draft.write_text(context.keyword)
        return 'success', draft, []

    def send(draft, work_dir, **kwargs):
        keyword = draft.read_text()
        events.append(('publish', keyword))
        intent, _, editor = pipeline._publish_markers(work_dir, draft)
        editor.touch()
        if keyword == 'unknown':
            intent.touch()
            return 'failed', '임시저장 결과 불명'
        if retry_fails or events.count(('publish', keyword)) == 1:
            return 'failed', '본문 입력 실패'
        return 'success', None

    monkeypatch.setattr(pipeline, 'run_crawling', crawl)
    monkeypatch.setattr(pipeline, 'run_generation', generate)
    monkeypatch.setattr(pipeline, 'run_publish', send)
    jobs = {name: queue.enqueue(pipeline.PipelineContext(keyword=name), name, auto_start=False)
            for name in ('unknown', 'first', 'second')}
    queue.start_pending()
    qtbot.waitUntil(lambda: queue.current_job() is None)
    expected = ['unknown', 'first', 'second', 'first', 'second']
    if retry_fails:
        expected.extend(('first', 'second'))
    assert events == [(step, name) for name in expected for step in ('crawl', 'generate', 'publish')]
    assert jobs['first'].attempt_count == jobs['second'].attempt_count == (3 if retry_fails else 2)
    assert queue.pending_jobs() == [jobs['unknown']]
    assert queue.review_recovery(jobs['unknown'].job_id) == 'unknown'
    restored = JobQueueManager()
    restored.restore()
    assert [job.task_id for job in restored.pending_jobs()] == [jobs['unknown'].task_id]


def test_full_retry_moves_behind_pending_and_keeps_attempt_limit_after_restart(tmp_path, monkeypatch, qtbot):
    monkeypatch.setattr(pipeline.config, 'QUEUE_STATE_JSON_PATH', tmp_path / 'queue.json')
    monkeypatch.setattr(pipeline.config, 'POST_RESULT_ROOT', tmp_path / 'results')
    monkeypatch.setattr(pipeline.config, '_WORK_ROOT', tmp_path)
    monkeypatch.setattr('source.ui.app.PipelineWorker', MagicMock())
    queue = JobQueueManager()
    first = queue.enqueue(pipeline.PipelineContext(keyword='first'), 'first')
    second = queue.enqueue(pipeline.PipelineContext(keyword='second'), 'second')
    workspace = first.context.queue_workspace
    pipeline.create_queue_workspace(first.context, workspace)
    original = workspace / 'draft.md'
    original.write_text('# Recoverable text', encoding='utf-8')
    temporary = workspace / 'result.json.tmp'
    temporary.touch()
    failure = {'steps': {'generate': {'status': 'failed'}}}
    queue._on_worker_finished(first.job_id, failure)
    assert queue.current_job() is second
    assert queue.pending_jobs() == [first]
    assert not workspace.exists()
    queue._on_worker_finished(second.job_id, {'steps': {'publish': {'status': 'success'}}})
    assert queue.current_job() is first
    assert first.attempt_count == 2

    restored = JobQueueManager()
    restored.restore()
    (job,) = restored.pending_jobs()
    assert job.task_id == first.task_id
    assert job.attempt_count == 2
    restored.start_pending()
    assert job.attempt_count == 3
    workspace = job.context.queue_workspace
    pipeline.create_queue_workspace(job.context, workspace)
    restored._on_worker_finished(job.job_id, failure)
    assert not restored.pending_jobs()
    assert restored.current_job() is None
    assert not workspace.exists()
    reopened = JobQueueManager()
    reopened.restore()
    assert not reopened.pending_jobs()


def test_image_failure_restarts_crawl_and_draft(tmp_path, monkeypatch, qtbot):
    monkeypatch.setattr(pipeline.config, 'QUEUE_STATE_JSON_PATH', tmp_path / 'queue.json')
    monkeypatch.setattr(pipeline.config, 'POST_RESULT_ROOT', tmp_path / 'results')
    monkeypatch.setattr(pipeline.config, '_WORK_ROOT', tmp_path)
    events = []

    def crawl(context, work_dir, **kwargs):
        events.append('crawl')
        assert context.use_crawling == (events.count('crawl') == 2)
        assert not (work_dir / 'post.md').exists()
        assert not list(pipeline.config.images_dir(work_dir).iterdir())
        return 'success'

    def generate(context, work_dir, messages, *, on_error, **kwargs):
        draft = work_dir / 'post.md'
        image = pipeline.config.images_dir(work_dir) / 'made.png'
        draft.write_text('# Body', encoding='utf-8')
        events.append('generate')
        if events.count('generate') == 1:
            image.touch()
            on_error('AI 이미지 결과 확인 · 이미지 없음')
            return 'failed', draft, []
        draft.write_text('# Fresh body', encoding='utf-8')
        image.touch()
        return 'success', draft, [image]

    monkeypatch.setattr(pipeline, 'run_crawling', crawl)
    monkeypatch.setattr(pipeline, 'run_generation', generate)
    publish = MagicMock(return_value=('success', None))
    monkeypatch.setattr(pipeline, 'run_publish', publish)
    queue = JobQueueManager()
    job = queue.enqueue(pipeline.PipelineContext(keyword='image', use_crawling=False, generate_images=True), 'image')
    qtbot.waitUntil(lambda: queue.current_job() is None)
    assert events == ['crawl', 'generate', 'crawl', 'generate']
    assert job.attempt_count == 2
    assert job.status == '완료'
    publish.assert_called_once()
    assert publish.call_args.args[0].read_text(encoding='utf-8') == '# Fresh body'


def test_failed_crawl_never_generates_and_retries_from_empty_workspace(tmp_path, monkeypatch, qtbot):
    monkeypatch.setattr(pipeline.config, 'QUEUE_STATE_JSON_PATH', tmp_path / 'queue.json')
    monkeypatch.setattr(pipeline.config, 'POST_RESULT_ROOT', tmp_path / 'results')
    monkeypatch.setattr(pipeline.config, '_WORK_ROOT', tmp_path)
    crawls = []

    def run_crawler(args, **kwargs):
        output = Path(args[args.index('--output-dir') + 1])
        assert not output.exists()
        output.mkdir()
        (output / 'partial.txt').touch()
        crawls.append(output)
        return 1

    monkeypatch.setattr(pipeline.subprocess_runner, 'run', run_crawler)
    generate = MagicMock()
    monkeypatch.setattr(pipeline, 'run_generation', generate)
    queue = JobQueueManager()
    job = queue.enqueue(pipeline.PipelineContext(keyword='failed crawl'), 'failed crawl')
    qtbot.waitUntil(lambda: queue.current_job() is None)
    assert job.attempt_count == len(crawls) == 3
    assert not any(path.parent.exists() for path in crawls)
    generate.assert_not_called()
