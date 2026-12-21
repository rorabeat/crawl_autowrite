import json
from pathlib import Path
import threading
from unittest.mock import MagicMock

import pytest
from PySide6.QtWidgets import QMessageBox

from source.core import pipeline
from source.ui.app import JobQueueManager, MultiTaskTab, PipelineWorker, TaskManager


def make_draft(root):
    work_dir = root / 'work'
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


def test_failed_job_stays_in_queue_and_resumes_its_exact_draft(tmp_path, monkeypatch, qtbot):
    monkeypatch.setattr(pipeline.config, 'QUEUE_STATE_JSON_PATH', tmp_path / 'queue.json')
    monkeypatch.setattr(pipeline.config, 'POST_RESULT_ROOT', tmp_path / 'results')
    monkeypatch.setattr(pipeline.config, 'TASKS_JSON_PATH', tmp_path / 'tasks.json')
    monkeypatch.setattr(pipeline.config, '_WORK_ROOT', tmp_path)
    ctx, draft = make_draft(pipeline.config.POST_RESULT_ROOT)
    failure = {'steps': {'generate': {'status': 'success'}, 'publish': {'status': 'failed'}}}
    (draft.parent / 'result.json').write_text(json.dumps(failure), encoding='utf-8')
    queue = JobQueueManager()
    job = queue.enqueue(ctx, 'article', auto_start=False)
    queue._current = queue._pending.pop()
    queue._on_worker_finished(job.job_id, failure)
    assert job.status == '초안 준비됨 · 임시저장 재시도'
    restored = JobQueueManager()
    restored.restore()
    (reopened,) = restored.pending_jobs()
    assert reopened.context.resume_only
    tab = MultiTaskTab(restored, TaskManager())
    qtbot.addWidget(tab)
    assert '초안 준비됨 · 임시저장 재시도' in tab.pending_list.item(0).text()

    sender = MagicMock(return_value=('success', None))
    monkeypatch.setattr(pipeline, 'run_publish', sender)
    resume = pipeline.resume_completed_draft(reopened.context, None, None, lambda path: path == draft)
    assert resume['steps']['generate']['status'] == 'reused'
    assert sender.call_args.args == (draft, draft.parent)
    restored._on_worker_finished(reopened.job_id, resume)
    assert reopened.status == '완료'
    assert restored.pending_jobs() == []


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
    assert queue.resolve_save_status(job.job_id, saved=False)
    assert job.status == '초안 준비됨 · 임시저장 재시도'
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
        assert retry.status == '초안 준비됨 · 임시저장 재시도'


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
def test_completed_job_starts_only_safe_draft_retries(tmp_path, monkeypatch, qtbot, retry_fails):
    monkeypatch.setattr(pipeline.config, 'QUEUE_STATE_JSON_PATH', tmp_path / 'queue.json')
    monkeypatch.setattr(pipeline.config, 'TASKS_JSON_PATH', tmp_path / 'tasks.json')
    queue = JobQueueManager()
    success = {'steps': {'publish': {'status': 'success'}}}
    failure = {'steps': {'generate': {'status': 'success'}, 'publish': {'status': 'failed'}}}
    jobs = {}
    for name, kind in [('unknown', 'intent'), ('editor', 'editor'), ('dirty', 'dirty'),
                       ('first', 'retry'), ('second', 'retry')]:
        ctx, draft = make_draft(tmp_path / name)
        (draft.parent / 'result.json').write_text(json.dumps(failure), encoding='utf-8')
        intent, _, editor = pipeline._publish_markers(draft.parent, draft)
        if kind == 'intent':
            intent.touch()
        elif kind == 'editor':
            editor.touch()
        elif kind == 'dirty':
            (draft.parent / f'.draft-recovery-{ctx.checkpoint_id}.json').write_text('{"dirty":true}')
        job = queue.enqueue(ctx, name, auto_start=False)
        queue._current = queue._pending.pop()
        queue._on_worker_finished(job.job_id, failure)
        jobs[name] = (job, draft)

    started = []
    release = threading.Event()

    def send(draft, work_dir, **kwargs):
        started.append(draft)
        release.wait(timeout=3)
        return ('failed', 'Chrome 연결 실패') if retry_fails else ('success', None)

    monkeypatch.setattr(pipeline, 'run_publish', send)
    generate = MagicMock(side_effect=AssertionError('existing draft must not be regenerated'))
    monkeypatch.setattr(pipeline, 'run_pipeline', generate)
    previous = queue.enqueue(pipeline.PipelineContext(keyword='previous'), 'previous', auto_start=False)
    queue._current = queue._pending.pop()
    tab = MultiTaskTab(queue, TaskManager())
    qtbot.addWidget(tab)
    reviews = []
    queue.review_requested.connect(lambda *args: reviews.append(args))
    queue._on_worker_finished(previous.job_id, success)
    try:
        qtbot.waitUntil(lambda: started == [jobs['first'][1]])
        assert queue.current_job() is jobs['first'][0]
        assert '자동 재시도' in tab.current_list.item(0).text()
        assert jobs['first'][0] not in queue.pending_jobs()
    finally:
        release.set()
        qtbot.waitUntil(lambda: queue.current_job() is None)
    expected = [jobs['first'][1]] if retry_fails else [jobs['first'][1], jobs['second'][1]]
    assert started == expected
    assert reviews == []
    assert all(jobs[name][0] in queue.pending_jobs() for name in ('unknown', 'editor', 'dirty'))
    generate.assert_not_called()
