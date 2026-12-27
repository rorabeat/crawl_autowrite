import importlib.util
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock
import pytest
from source.core import pipeline


def test_publish_restarts_without_port_file(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, '_save_diagnostic_log', MagicMock())
    monkeypatch.setattr(pipeline.config, 'PUBLISHER_DIR', tmp_path / 'source' / 'NaverAutoWrite')
    monkeypatch.setattr(pipeline.image_optimizer, 'prepare_publish_images', lambda *a: (a[0], None))
    run = MagicMock(return_value=0)
    monkeypatch.setattr(pipeline.subprocess_runner, 'run', run)
    assert pipeline.run_publish(tmp_path / 'post.md', tmp_path)[0] == 'success'
    run.assert_called_once()


def test_publish_logs_table_recovery_warning(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline.image_optimizer, 'prepare_publish_images', lambda *a: (a[0], None))
    log = MagicMock()
    monkeypatch.setattr(pipeline, '_save_diagnostic_log', log)

    def run(*args, on_output, **kwargs):
        on_output('진단: 표 경고 - 열 너비 목표 미달')
        on_output('진단: 표 1 실패 - 단계=셀 입력 (1행 1열), 목표=4행 3열')
        on_output('진단: 표 대체 작성 시작 - 새 탭')
        on_output('진단: 표 대체 텍스트 적용 - 블록=2, 행=4, 열=3')
        return 0

    monkeypatch.setattr(pipeline.subprocess_runner, 'run', run)
    assert pipeline.run_publish(tmp_path / 'post.md', tmp_path) == ('success', None)
    log.assert_called_once()
    assert log.call_args.args[1] == '표 텍스트 대체 1건'
    assert log.call_args.kwargs['outcome'] == '경고'


def test_publish_reports_skipped_image_as_warning(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline.image_optimizer, 'prepare_publish_images', lambda *a: (a[0], None))
    log = MagicMock()
    monkeypatch.setattr(pipeline, '_save_diagnostic_log', log)

    def run(*args, on_output, **kwargs):
        on_output('진단: 이미지 첨부 생략 - 블록=14')
        on_output('진단: 이미지 첨부 생략 - 블록=14')
        return 0

    monkeypatch.setattr(pipeline.subprocess_runner, 'run', run)
    assert pipeline.run_publish(tmp_path / 'post.md', tmp_path) == ('success', '이미지 첨부 생략 1건')
    log.assert_called_once()
    assert log.call_args.kwargs['outcome'] == '경고'


@pytest.mark.parametrize(("diagnostic", "warning"), [
    ("실패한 링크와 문구 제외", "실패한 링크와 문구 제외 1건"),
    ("본문 문구 유지, 링크 제외", "본문 문구 유지, 링크 제외 1건"),
])
def test_publish_reports_one_omitted_link(tmp_path, monkeypatch, diagnostic, warning):
    monkeypatch.setattr(pipeline.image_optimizer, 'prepare_publish_images', lambda *a: (a[0], None))
    log = MagicMock()
    monkeypatch.setattr(pipeline, '_save_diagnostic_log', log)

    def run(*args, on_output, **kwargs):
        on_output('진단: 링크 미리보기 실패 - 번호=7')
        on_output(f'진단: {diagnostic} - 1건')
        return 0

    monkeypatch.setattr(pipeline.subprocess_runner, 'run', run)
    assert pipeline.run_publish(tmp_path / 'post.md', tmp_path) == ('success', warning)
    assert log.call_args.args[1] == warning
    assert log.call_args.kwargs['outcome'] == '경고'


@pytest.mark.parametrize('managed,recovered', [(False, False), (True, False), (True, True)])
@pytest.mark.parametrize('authenticated,saved,input_failed,editor_timeout', [
    (True, True, False, False), (True, False, False, False), (True, None, False, False),
    (False, False, False, False), (True, True, True, False), (True, True, 'native', False),
    (True, True, 'both', False), (True, True, 'image', False), (True, True, 'stuck', False),
    (True, True, 'link_blocked', False), (True, True, 'link_omitted', False),
    (True, False, 'link_omitted', False), (True, True, False, True),
])
def test_cli_reuses_session_without_login(tmp_path, monkeypatch, authenticated, saved, input_failed, managed, recovered, editor_timeout):
    profile = tmp_path / 'chrome'; profile.mkdir()
    (profile / 'DevToolsActivePort').write_text('12345\n/devtools/browser/test\n')
    draft = tmp_path / 'post.md'; draft.write_text('# test')
    monkeypatch.setenv('NAVER_CHROME_PROFILE', str(profile))
    confirmation = tmp_path / '.save-confirmed-test.json'
    editor_opened = tmp_path / '.editor-opened-test.json'
    if managed:
        monkeypatch.setenv('NAVER_SAVE_JOURNAL', str(tmp_path / '.save-intent-test.json'))
        monkeypatch.setenv('NAVER_SAVE_CONFIRMED', str(confirmation))
        monkeypatch.setenv('NAVER_EDITOR_OPENED', str(editor_opened))
    monkeypatch.setattr(sys, 'argv', ['main.py', '--md', str(draft)])
    context = MagicMock()
    pages = [context.new_page.return_value, MagicMock(), MagicMock(), MagicMock()]
    context.new_page.side_effect = pages[1:] if recovered else pages
    for page in pages:
        page.is_closed.return_value = False
    context.cookies.return_value = [{'name': 'NID_AUT', 'value': 'fake'}] if authenticated else []
    playwright = MagicMock(); playwright.chromium.connect_over_cdp.return_value.contexts = [context]
    manager = MagicMock(); manager.__enter__.return_value = playwright
    monkeypatch.setattr('playwright.sync_api.sync_playwright', lambda: manager)
    login = types.ModuleType('naver_login')
    login.start_cancel_watchdog = lambda: None
    login.RC_SAVE_UNKNOWN = 7
    for name in ('LoginFailedError', 'AuthChallengeTimeoutError', 'SessionVerificationError'):
        setattr(login, name, type(name, (Exception,), {}))
    editor = MagicMock(); editor.save_draft.return_value = saved; editor.EditorError = type('EditorError', (Exception,), {})
    editor.EditorTitleReadyTimeout = type('EditorTitleReadyTimeout', (editor.EditorError,), {})
    if editor_timeout:
        editor.open_editor.side_effect = [editor.EditorTitleReadyTimeout(), MagicMock()]
    editor.NativeTableError = type('NativeTableError', (editor.EditorError,), {})
    editor.ImageUploadTimeout = type('ImageUploadTimeout', (editor.EditorError,), {})
    editor.LinkInsertionError = type('LinkInsertionError', (editor.EditorError,), {})
    if saved is None:
        editor.save_draft.side_effect = editor.EditorError('save click failed')
    if input_failed in ('native', 'both'):
        editor.input_body.side_effect = [editor.NativeTableError('native table failed'),
                                         editor.EditorError('table retry failed') if input_failed == 'both' else None]
    elif input_failed in ('image', 'stuck'):
        def input_body(*args, image_failures, **kwargs):
            failures = image_failures.get(14, 0)
            if failures < (3 if input_failed == 'stuck' else 1):
                image_failures[14] = failures + 1
                raise editor.ImageUploadTimeout()
            return []
        editor.input_body.side_effect = input_body
    elif input_failed == 'link_blocked':
        editor.input_body.side_effect = editor.LinkInsertionError('uncertain link')
    elif input_failed == 'link_omitted':
        editor.input_body.return_value = ['https://good.test/']
    elif input_failed:
        editor.input_body.side_effect = editor.EditorError('table input failed')
    cfg = types.ModuleType('config'); cfg.load_config = lambda *a: types.SimpleNamespace(blog_id='', category=None)
    parser = types.ModuleType('md_parser'); parser.parse_markdown = lambda *a: types.SimpleNamespace(title='test')
    for name, module in [('naver_login',login),('editor',editor),('config',cfg),('md_parser',parser)]:
        monkeypatch.setitem(sys.modules,name,module)
    from contextlib import contextmanager
    @contextmanager
    def chrome_session(*args, restart_if_idle=False, recovery_tab_url=None):
        assert not restart_if_idle
        assert recovery_tab_url.startswith('about:blank#naver-draft-')
        pages[0].url = recovery_tab_url
        context.pages = [MagicMock(url='https://example.com/existing-draft'), *pages[:int(recovered)]]
        yield context
    def require_auth(*args, **kwargs):
        if not authenticated:
            raise login.LoginFailedError('expired')
    login.result_code = lambda exc: 2
    session = types.ModuleType('login_session.session')
    session.chrome_session = chrome_session
    session.require_chrome_auth = require_auth
    monkeypatch.setitem(sys.modules, 'login_session.session', session)
    spec = importlib.util.spec_from_file_location('publish_test_main' , Path(__file__).parents[1]/'source/NaverAutoWrite/main.py')
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    body_failed = input_failed in (True, 'both', 'link_blocked')
    assert module.main() == (2 if body_failed else ((0 if saved else 7) if authenticated else 2))
    editor.publish.assert_not_called()
    if authenticated and not body_failed:
        assert editor.verify_link_cards.call_args.kwargs == {'draft': True}
    assert editor.save_draft.call_count == int(authenticated and not body_failed)
    if authenticated:
        assert editor.open_editor.call_args_list[0].args[0] is pages[0]
        pages[0].bring_to_front.assert_called_once()
    if editor_timeout:
        assert editor.open_editor.call_count == 2
        assert editor.open_editor.call_args.args[0] is pages[1]
        assert editor.open_editor.call_args.kwargs == {'retry_title_in_new_tab': False}
        editor.input_title.assert_called_once()
        editor.save_draft.assert_called_once_with(pages[1])
    for page in pages:
        page.close.assert_not_called()
        if authenticated and saved and not body_failed and page is editor.save_draft.call_args.args[0]:
            page.goto.assert_called_once_with('about:blank#naver-draft-idle', timeout=5000)
        else:
            page.goto.assert_not_called()
    context.pages[0].close.assert_not_called()
    if input_failed in ('native', 'both', 'image', 'stuck'):
        body_calls = 4 if input_failed == 'stuck' else 2
        assert editor.input_body.call_count == body_calls
        assert all(call.kwargs['base_dir'] == draft.parent for call in editor.input_body.call_args_list)
        assert context.new_page.call_count == body_calls - int(recovered)
        if not body_failed:
            editor.save_draft.assert_called_once_with(pages[body_calls - 1])
        else:
            pages[1].close.assert_not_called()
    journals = list(tmp_path.glob('.save-intent-*.json'))
    assert bool(journals) == (authenticated and not saved)
    if managed:
        assert editor_opened.exists() == authenticated
        assert confirmation.exists() == (authenticated and saved is True and not body_failed)
        if confirmation.exists():
            assert module.main() == 0
            assert editor.save_draft.call_count == 1
    if input_failed in ('link_blocked', 'link_omitted'):
        assert context.new_page.call_count == 1 - int(recovered)
        editor.input_body.assert_called_once()
        if input_failed == 'link_blocked':
            pages[0].close.assert_not_called()
            editor.save_draft.assert_not_called()
        else:
            editor.save_draft.assert_called_once_with(pages[0])
    elif input_failed:
        context.new_page.return_value.close.assert_not_called()
    if authenticated and not saved:
        context.new_page.return_value.close.assert_not_called()
        assert module.main() == 7
        assert editor.save_draft.call_count == 1
    context.close.assert_not_called()
    playwright.chromium.launch_persistent_context.assert_not_called()
