import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from unittest.mock import MagicMock
import pytest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox
from source.ui import app as ui

@pytest.fixture(scope='module')
def qt():
    return QApplication.instance() or QApplication([])

@pytest.mark.parametrize('rc,status',[(0,'authenticated'),(2,'unauthenticated'),(3,'unknown'),(5,'unknown'),(8,'unknown'),(-1,'unknown'),(6,'canceled')])
def test_check_only_cli(monkeypatch,rc,status):
    run=MagicMock(return_value=rc)
    monkeypatch.setattr(ui.pipeline.subprocess_runner,'run',run)
    result,message=ui.pipeline.check_publish_login()
    assert result==status
    args=run.call_args.args[0]
    assert '--interactive' not in args
    assert run.call_args.kwargs['env']['NAVER_CHROME_PROFILE']==str(ui.pipeline.config.publish_profile())
    if rc==2:
        assert '설정' in message and '네이버 로그인' in message

@pytest.mark.parametrize('bulk',[False,True])
def test_generate_accepts_without_login_check(qt,monkeypatch,bulk):
    check=MagicMock(side_effect=AssertionError('generation must not check login'))
    monkeypatch.setattr(ui.pipeline,'check_publish_login',check)
    monkeypatch.setattr(ui.pipeline,'run_prelogin',check)
    monkeypatch.setattr(ui.pipeline,'save_input_defaults',lambda *a:None)
    dialog=ui.TaskEditDialog()
    if bulk:
        dialog.bulk_mode_checkbox.setChecked(True)
        dialog.bulk_keyword_edit.setPlainText('테스트 하나\n테스트 둘')
    else:
        dialog.keyword_edit.setText('테스트')
    dialog._on_accept()
    assert dialog.result()==QDialog.Accepted
    check.assert_not_called()
    assert len(dialog.get_task_items())==(2 if bulk else 1)
    dialog.close()
