import os
import threading
from pathlib import Path
from unittest.mock import patch

import config
from source.core import pipeline


def test_manual_login_and_publish_use_same_profile(tmp_path, monkeypatch):
    from unittest.mock import MagicMock
    monkeypatch.setattr(config, "_WORK_ROOT", tmp_path)
    monkeypatch.setattr(config, "PUBLISHER_DIR", tmp_path / "source" / "NaverAutoWrite")
    run = MagicMock(return_value=0)
    monkeypatch.setattr(pipeline.subprocess_runner, "run", run)
    monkeypatch.setattr(pipeline.image_optimizer, "prepare_publish_images", lambda *a: (a[0], None))
    md = tmp_path / "post.md"
    md.write_text("# test", encoding="utf-8")
    assert pipeline.run_prelogin(interactive=True)
    assert pipeline.run_publish(md, tmp_path)[0] == "success"
    login, publish = run.call_args_list
    assert login.kwargs['env']['NAVER_CHROME_PROFILE'] == publish.kwargs['env']['NAVER_CHROME_PROFILE']
    assert Path(login.kwargs['env']['NAVER_CHROME_PROFILE']) == tmp_path / 'data' / 'chrome-publish-profile'
    assert '--interactive' in login.args[0]
    run.return_value = 3
    assert not pipeline.run_prelogin(interactive=True)


def test_button_starts_publisher_worker_without_account_dialog(monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from source.ui.shopping_ui import ShoppingPages
    app = QApplication.instance() or QApplication([])
    pages = ShoppingPages(lambda *args: None, lambda *args, **kwargs: None,
                          lambda *args: (_ for _ in ()).throw(AssertionError("unexpected account dialog")),
                          lambda *args: None)
    with patch("source.ui.shopping_ui.PublisherLoginWorker.start") as start:
        pages.login_publisher()
        start.assert_called_once()
        assert pages.worker.account_id == pipeline.default_account_id()
