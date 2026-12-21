from pathlib import Path
from source.core import pipeline


def test_generation_does_not_force_authentication(monkeypatch):
    monkeypatch.setattr(pipeline.subprocess_runner, 'run', lambda *a, **k: (_ for _ in ()).throw(AssertionError('unrequested login')))
    assert pipeline.run_prelogin()


def test_publish_failure_preserves_draft(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline.config, "PUBLISH_LOG_DIR", tmp_path / "log")
    draft = tmp_path / 'post.md'
    draft.write_text('# Title', encoding='utf-8')
    monkeypatch.setattr(pipeline.image_optimizer, 'prepare_publish_images', lambda *a: (draft, None))
    monkeypatch.setattr(pipeline.subprocess_runner, 'run', lambda *a, **k: 2)
    status, message = pipeline.run_publish(draft, tmp_path)
    assert status == 'failed'
    assert '재로그인' in message
    assert draft.read_text(encoding='utf-8') == '# Title'


def test_chrome_launch_has_no_automation_flags(tmp_path, monkeypatch):
    chrome = tmp_path / 'chrome.exe'
    chrome.touch()
    monkeypatch.setattr(pipeline.shutil, 'which', lambda name: str(chrome))
    calls = []
    monkeypatch.setattr(pipeline.subprocess, 'Popen', lambda args, **kw: calls.append(args))
    pipeline.open_regular_chrome('https://nid.naver.com/nidlogin.login')
    assert len(calls[0]) == 2
    assert not any(arg.startswith('--') for arg in calls[0])
