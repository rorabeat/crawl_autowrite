from source.ui.app import PipelineWorker
from source.ui.app import pipeline


def test_generation_does_not_validate_account(monkeypatch):
    for name in ('pin_account', 'account_snapshot_matches', 'run_prelogin'):
        monkeypatch.setattr(pipeline, name, lambda *a, **k: (_ for _ in ()).throw(AssertionError('account check')))
    monkeypatch.setattr(pipeline, 'resume_completed_draft', lambda *a, **kw: None)
    calls = []
    monkeypatch.setattr(pipeline, 'run_pipeline', lambda context, **kw: calls.append(context) or {'steps': {}})
    context = pipeline.PipelineContext(account_id='deleted-account', keyword='test')
    worker = PipelineWorker(context)
    worker.run()
    assert calls == [context]

