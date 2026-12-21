import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from unittest.mock import MagicMock,patch
import pytest
from PySide6.QtWidgets import QApplication
from source.ui import app as ui
from source.core import pipeline as core_pipeline
from source.ui.shopping_ui import ShoppingPages,PublisherLoginWorker

@pytest.mark.parametrize('rc,expected',[(0,True),(3,False),(5,False),(6,False),(8,False)])
def test_logout_command_uses_same_profile(monkeypatch,rc,expected):
    run=MagicMock(return_value=rc);output=[]
    monkeypatch.setattr(ui.pipeline.subprocess_runner,'run',run)
    assert ui.pipeline.run_logout(on_output=output.append)==expected
    assert '--logout' in run.call_args.args[0]
    assert '--interactive' not in run.call_args.args[0]
    assert run.call_args.kwargs['env']['NAVER_CHROME_PROFILE']==str(ui.pipeline.config.publish_profile())
    assert core_pipeline._chrome_account_lock.acquire(False)
    core_pipeline._chrome_account_lock.release()
    if not expected:assert output

def test_logout_blocked_while_publishing(monkeypatch):
    run=MagicMock();monkeypatch.setattr(ui.pipeline.subprocess_runner,'run',run)
    assert core_pipeline._chrome_account_lock.acquire(False)
    try:assert not ui.pipeline.run_logout()
    finally:core_pipeline._chrome_account_lock.release()
    run.assert_not_called()

@pytest.mark.parametrize('worker_class',[ui.PreloginWorker,PublisherLoginWorker])
def test_logout_worker_does_not_login(monkeypatch,worker_class):
    logout=MagicMock(return_value=True);login=MagicMock()
    monkeypatch.setattr(ui.pipeline,'run_logout',logout)
    monkeypatch.setattr(ui.pipeline,'run_prelogin',login)
    worker=worker_class(None,logout=True);worker.run()
    logout.assert_called_once();login.assert_not_called()

def test_settings_logout_button(monkeypatch):
    qt=QApplication.instance() or QApplication([])
    pages=ShoppingPages(lambda *a:None,lambda *a,**k:None,lambda *a:None,lambda *a:None)
    with patch.object(PublisherLoginWorker,'start') as start:
        pages.publisher_logout_button.click()
        start.assert_called_once()
        assert pages.worker.logout
        assert not pages.publisher_login_button.isEnabled()
        assert not pages.publisher_logout_button.isEnabled()
    pages._publisher_logout_finished(True)
    assert '로그아웃됨' in pages.publisher_login_status.text()
    pages._finished()
    assert pages.publisher_logout_button.isEnabled()
    pages._publisher_logout_finished(False)
    assert '실패' in pages.publisher_login_status.text()

def test_general_logout_button(monkeypatch):
    qt=QApplication.instance() or QApplication([])
    monkeypatch.setattr(ui.pipeline,'save_input_defaults',lambda *a:None)
    tab=ui.InputTab()
    with patch.object(ui.PreloginWorker,'start') as start:
        tab.logout_button.click()
        start.assert_called_once()
        assert tab.prelogin_worker().logout
        assert not tab.login_button.isEnabled()
        assert not tab.logout_button.isEnabled()
    tab._on_login_finished(True)
    assert '로그아웃됨' in tab.login_status_label.text()
    assert tab.login_button.isEnabled() and tab.logout_button.isEnabled()
    tab._on_login_finished(False)
    assert '실패' in tab.login_status_label.text()
    tab.close()
