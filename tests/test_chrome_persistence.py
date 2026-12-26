"""CDP persistence regressions; never touch the user's Chrome profile."""
import importlib.util
import json
import subprocess
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock
import pytest

@pytest.fixture
def session(monkeypatch):
    cfg = types.ModuleType('config'); cfg.Config = object
    monkeypatch.setitem(sys.modules, 'config', cfg)
    spec = importlib.util.spec_from_file_location('cdp_session_test', Path('source/NaverAutoWrite/login_session/session.py'))
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module

@pytest.mark.parametrize('text', ['0\n/devtools/browser/id', '65536\n/devtools/browser/id', '123\n//evil', '123\n/devtools/browser/id?token=x', 'bad'])
def test_invalid_endpoint(session, tmp_path, text):
    (tmp_path/'DevToolsActivePort').write_text(text)
    with pytest.raises(session.BrowserConnectionError):
        session.chrome_endpoint(tmp_path)

def test_new_chrome_does_not_inherit_login_output_pipe(session, tmp_path, monkeypatch):
    monkeypatch.setattr(session.shutil, 'which', lambda _: 'chrome.exe')
    launch = MagicMock()
    monkeypatch.setattr(subprocess, 'Popen', launch)
    with (tmp_path / 'chrome-stderr.log').open('wb') as stderr:
        session.launch_profile_chrome(tmp_path, stderr=stderr)
        assert launch.call_args.kwargs == {
            'stdin': subprocess.DEVNULL, 'stdout': subprocess.DEVNULL,
            'stderr': stderr, 'close_fds': True,
        }


@pytest.mark.parametrize('stale', [False, True])
def test_missing_or_stale_relaunches_once(session, tmp_path, monkeypatch, stale):
    if stale:
        (tmp_path/'DevToolsActivePort').write_text('1234\n/devtools/browser/id')
        monkeypatch.setattr(session, '_chrome_endpoint_is_live', lambda _: False)
    pw = MagicMock(); browser = MagicMock()
    pw.chromium.connect_over_cdp.side_effect = [RuntimeError(), browser] if stale else [browser]
    def launch(profile, *, stderr):
        assert profile == tmp_path
        (profile/'DevToolsActivePort').write_text('1234\n/devtools/browser/id')
        return MagicMock(poll=MagicMock(return_value=None))
    launch_mock = MagicMock(side_effect=launch)
    monkeypatch.setattr(session, 'launch_profile_chrome', launch_mock)
    with session.chrome_session(pw, tmp_path) as ctx:
        assert ctx == browser.contexts[0]
    launch_mock.assert_called_once()
    browser.close.assert_not_called()
    browser.contexts[0].close.assert_not_called()
    lock = session._ProfileLock(tmp_path); lock.close()

def test_existing_connection_and_lock(session, tmp_path, monkeypatch):
    (tmp_path/'DevToolsActivePort').write_text('1234\n/devtools/browser/id')
    pw = MagicMock(); launch = MagicMock(); monkeypatch.setattr(session,'launch_profile_chrome',launch)
    with session.chrome_session(pw,tmp_path):
        with pytest.raises(session.ProfileLockError):
            session._ProfileLock(tmp_path)
    launch.assert_not_called()


@pytest.mark.parametrize('recovered', [True, False])
def test_live_endpoint_retries_attachment_without_launch(session, tmp_path, monkeypatch, capsys, recovered):
    (tmp_path/'DevToolsActivePort').write_text('1234\n/devtools/browser/id')
    monkeypatch.setattr(session, '_chrome_endpoint_is_live', lambda _: True)
    launch = MagicMock()
    monkeypatch.setattr(session, 'launch_profile_chrome', launch)
    probe = MagicMock()
    monkeypatch.setattr(session, '_probe_browser_cdp', probe)
    pw = MagicMock()
    pw.chromium.connect_over_cdp.side_effect = [TimeoutError(), MagicMock() if recovered else TimeoutError()]
    if recovered:
        with session.chrome_session(pw, tmp_path):
            pass
    else:
        with pytest.raises(session.BrowserConnectionError, match='실행 중이지만') as exc:
            with session.chrome_session(pw, tmp_path):
                pytest.fail('must not authenticate')
        assert '발행용 Chrome 창에서 작업 내용을 보존' in str(exc.value)
    launch.assert_not_called()
    assert probe.called == (not recovered)
    assert [call.kwargs for call in pw.chromium.connect_over_cdp.call_args_list] == [
        {'timeout': 1500, 'no_defaults': True}, {'timeout': 8000, 'no_defaults': True}
    ]
    output = capsys.readouterr().out
    assert 'CDP 첫 연결 (경과=' in output and 'HTTP 상태 확인 (경과=' in output
    assert 'CDP 재연결 (경과=' in output and '제한=8000ms' in output


def test_retry_uses_live_endpoint_written_after_initial_timeout(session, tmp_path, monkeypatch):
    port_file = tmp_path / 'DevToolsActivePort'
    port_file.write_text('1234\n/devtools/browser/old')
    old_endpoint = session.chrome_endpoint(tmp_path)
    browser = MagicMock()

    def connect(endpoint, *, timeout, no_defaults=False):
        if endpoint == old_endpoint:
            port_file.write_text('5678\n/devtools/browser/new')
            raise TimeoutError
        assert endpoint == session.chrome_endpoint(tmp_path)
        assert (timeout, no_defaults) == (8000, True)
        return browser

    probe = MagicMock(return_value=True)
    launch = MagicMock()
    monkeypatch.setattr(session, '_chrome_endpoint_is_live', probe)
    monkeypatch.setattr(session, 'launch_profile_chrome', launch)
    playwright = types.SimpleNamespace(chromium=types.SimpleNamespace(connect_over_cdp=connect))
    with session.chrome_session(playwright, tmp_path) as context:
        assert context is browser.contexts[0]
    probe.assert_called_once_with(session.chrome_endpoint(tmp_path))
    launch.assert_not_called()
    browser.close.assert_not_called()


def test_retry_supports_older_playwright(session, tmp_path, monkeypatch):
    (tmp_path / 'DevToolsActivePort').write_text('1234\n/devtools/browser/id')
    monkeypatch.setattr(session, '_chrome_endpoint_is_live', lambda _: True)
    browser = MagicMock()
    timeouts = []

    def connect(endpoint, *, timeout):
        timeouts.append(timeout)
        if timeout == 1500:
            raise TimeoutError
        return browser

    playwright = types.SimpleNamespace(chromium=types.SimpleNamespace(connect_over_cdp=connect))
    with session.chrome_session(playwright, tmp_path) as context:
        assert context is browser.contexts[0]
    assert timeouts == [1500, 8000]


def test_unknown_http_status_preserves_the_existing_profile(session, tmp_path, monkeypatch):
    port_file = tmp_path / 'DevToolsActivePort'
    port_file.write_text('1234\n/devtools/browser/id')
    connection = MagicMock()
    connection.getresponse.side_effect = TimeoutError
    monkeypatch.setattr(session.http.client, 'HTTPConnection', MagicMock(return_value=connection))
    launch = MagicMock()
    restart = MagicMock()
    monkeypatch.setattr(session, 'launch_profile_chrome', launch)
    monkeypatch.setattr(session, '_restart_idle_app_chrome', restart)
    playwright = MagicMock()
    playwright.chromium.connect_over_cdp.side_effect = TimeoutError
    with pytest.raises(session.BrowserConnectionError, match='초안 준비됨 · 임시저장 재시도'):
        with session.chrome_session(playwright, tmp_path, restart_if_idle=True):
            pytest.fail('must not authenticate')
    launch.assert_not_called()
    restart.assert_not_called()
    assert port_file.read_text() == '1234\n/devtools/browser/id'


def test_raw_cdp_probe_uses_only_browser_command_and_redacts_response(session, monkeypatch, capsys):
    endpoint = 'ws://127.0.0.1:1234/devtools/browser/id'
    websocket = pytest.importorskip('websocket')
    socket = MagicMock()
    socket.recv.return_value = json.dumps({'id': 1, 'result': {'product': 'private-marker'}})
    monkeypatch.setattr(websocket, 'create_connection', MagicMock(return_value=socket))
    session._probe_browser_cdp(endpoint)
    assert json.loads(socket.send.call_args.args[0]) == {'id': 1, 'method': 'Browser.getVersion'}
    socket.send.assert_called_once()
    socket.close.assert_called_once()
    output = capsys.readouterr().out
    assert '결과=응답 확인' in output
    assert 'private-marker' not in output
    assert endpoint not in output


@pytest.mark.parametrize('blocked', [None, 'owner', 'pid', 'tab', 'exit'])
def test_recovery_closes_only_verified_idle_app_browser(session, tmp_path, monkeypatch, capsys, blocked):
    endpoint = 'ws://127.0.0.1:1234/devtools/browser/id'
    (tmp_path / 'DevToolsActivePort').write_text('1234\n/devtools/browser/id')
    owner = {'endpoint': session._endpoint_fingerprint(endpoint), 'pid': 123}
    if blocked != 'owner':
        (tmp_path / session.CHROME_OWNER_FILENAME).write_text(json.dumps(owner))
    tab_url = 'https://blog.naver.com/private-draft' if blocked == 'tab' else 'about:blank'
    socket = MagicMock()
    socket.recv.side_effect = [
        json.dumps({'id': 1, 'result': {'processInfo': [{'type': 'browser', 'id': 321 if blocked == 'pid' else 123}]}}),
        json.dumps({'id': 2, 'result': {'targetInfos': [{'type': 'page', 'url': tab_url}]}}),
    ]
    websocket = pytest.importorskip('websocket')
    create_connection = MagicMock(return_value=socket)
    monkeypatch.setattr(websocket, 'create_connection', create_connection)
    api = types.SimpleNamespace(SYNCHRONIZE=0x100000, WAIT_OBJECT_0=0,
                                OpenProcess=MagicMock(), CloseHandle=MagicMock(),
                                WaitForSingleObject=MagicMock(return_value=258 if blocked == 'exit' else 0))
    monkeypatch.setitem(sys.modules, '_winapi', api)
    if blocked:
        with pytest.raises(session.BrowserConnectionError) as error:
            session._restart_idle_app_chrome(tmp_path, endpoint)
        assert 'private-draft' not in str(error.value)
        if blocked == 'tab':
            assert '작업 내용을 보존' in str(error.value)
            assert '초안 준비됨 · 임시저장 재시도' in str(error.value)
    else:
        session._restart_idle_app_chrome(tmp_path, endpoint)
    commands = [json.loads(call.args[0])['method'] for call in socket.send.call_args_list]
    assert ('Browser.close' in commands) == (blocked in (None, 'exit'))
    assert create_connection.called == (blocked != 'owner')
    assert api.CloseHandle.called == (blocked not in ('owner', 'pid'))
    output = capsys.readouterr().out
    if blocked == 'tab':
        assert commands == ['SystemInfo.getProcessInfo', 'Target.getTargets']
        assert '페이지=1, 작업 가능 페이지=1, 기타 대상=0' in output
    if blocked == 'owner':
        assert '단계=앱 실행 기록 읽기, 예외=FileNotFoundError' in output
    assert 'private-draft' not in output


def test_recovery_relaunches_once_and_records_new_app_browser(session, tmp_path, monkeypatch):
    port_file = tmp_path / 'DevToolsActivePort'
    port_file.write_text('1234\n/devtools/browser/old')
    old_endpoint = session.chrome_endpoint(tmp_path)
    pw, browser = MagicMock(), MagicMock()
    pw.chromium.connect_over_cdp.side_effect = [TimeoutError(), TimeoutError(), browser]
    websocket = pytest.importorskip('websocket')
    socket = MagicMock()
    socket.recv.return_value = json.dumps({'id': 1, 'result': {
        'processInfo': [{'type': 'browser', 'id': 456}]}})
    monkeypatch.setattr(websocket, 'create_connection', MagicMock(return_value=socket))
    monkeypatch.setattr(session, '_chrome_endpoint_is_live', lambda _: True)
    monkeypatch.setattr(session, '_probe_browser_cdp', MagicMock())
    restart = MagicMock()
    monkeypatch.setattr(session, '_restart_idle_app_chrome', restart)

    def launch(profile, *, stderr):
        restart.assert_called_once_with(tmp_path, old_endpoint)
        return MagicMock(pid=456, poll=MagicMock(return_value=None))

    launch_mock = MagicMock(side_effect=launch)
    monkeypatch.setattr(session, 'launch_profile_chrome', launch_mock)
    monkeypatch.setattr(session.time, 'sleep', lambda _: port_file.write_text('5678\n/devtools/browser/new'))
    with session.chrome_session(pw, tmp_path, restart_if_idle=True) as context:
        assert context == browser.contexts[0]
    launch_mock.assert_called_once()
    new_endpoint = session.chrome_endpoint(tmp_path)
    assert [call.args[0] for call in pw.chromium.connect_over_cdp.call_args_list] == [old_endpoint, old_endpoint, new_endpoint]
    owner = json.loads((tmp_path / session.CHROME_OWNER_FILENAME).read_text())
    assert owner == {'endpoint': session._endpoint_fingerprint(new_endpoint), 'pid': 456}


@pytest.mark.parametrize('outcome', ['connected', 'timed_out', 'navigated'])
def test_recovery_tab_preserves_existing_browser(session, tmp_path, monkeypatch, outcome):
    (tmp_path / 'DevToolsActivePort').write_text('1234\n/devtools/browser/existing')
    endpoint = session.chrome_endpoint(tmp_path)
    tab_url = 'about:blank#naver-draft-test'
    browser = MagicMock()
    pw = MagicMock()
    recovery_result = TimeoutError() if outcome == 'timed_out' else browser
    pw.chromium.connect_over_cdp.side_effect = [TimeoutError(), TimeoutError(), recovery_result]
    monkeypatch.setattr(session, '_chrome_endpoint_is_live', lambda _: True)
    websocket = pytest.importorskip('websocket')
    socket = MagicMock()
    socket.recv.side_effect = [json.dumps(response) for response in [
        {'id': 1, 'result': {}},  # Browser.getVersion
        {'id': 1, 'result': {'targetId': 'recovery'}},
        {'id': 1, 'result': {'targetInfo': {
            'url': 'https://example.com/edited' if outcome == 'navigated' else tab_url}}},
        {'id': 2, 'result': {'success': True}},
    ]]
    monkeypatch.setattr(websocket, 'create_connection', MagicMock(return_value=socket))
    launch = MagicMock()
    restart = MagicMock(side_effect=session.BrowserConnectionError('기존 작업 탭 보존'))
    monkeypatch.setattr(session, 'launch_profile_chrome', launch)
    monkeypatch.setattr(session, '_restart_idle_app_chrome', restart)

    def connect():
        with session.chrome_session(pw, tmp_path, restart_if_idle=True, recovery_tab_url=tab_url) as context:
            assert context is browser.contexts[0]

    if outcome == 'timed_out':
        with pytest.raises(session.BrowserConnectionError, match='기존 작업 탭 보존'):
            connect()
        restart.assert_called_once_with(tmp_path, endpoint)
    else:
        connect()
        restart.assert_not_called()

    commands = [json.loads(call.args[0]) for call in socket.send.call_args_list]
    assert commands[1]['params'] == {'url': tab_url, 'background': True}
    assert all(command.get('params', {}).get('targetId') == 'recovery' for command in commands[2:])
    expected = ['Browser.getVersion', 'Target.createTarget', 'Target.getTargetInfo']
    if outcome != 'navigated':
        expected.append('Target.closeTarget')
    assert [command['method'] for command in commands] == expected
    endpoints = [call.args[0] for call in pw.chromium.connect_over_cdp.call_args_list]
    assert endpoints[:2] == [endpoint] * 2
    assert len(endpoints) == 3 and endpoints[2] != endpoint
    assert endpoints[2].startswith('ws://127.0.0.1:')
    launch.assert_not_called()


def test_writer_never_restarts_live_chrome(session, tmp_path, monkeypatch):
    (tmp_path / 'DevToolsActivePort').write_text('1234\n/devtools/browser/existing')
    pw = MagicMock()
    pw.chromium.connect_over_cdp.side_effect = TimeoutError()
    monkeypatch.setattr(session, '_idle_draft_target', lambda *_: None)
    monkeypatch.setattr(session, '_chrome_endpoint_is_live', lambda _: True)
    monkeypatch.setattr(session, '_probe_browser_cdp', MagicMock())
    monkeypatch.setattr(session, '_open_recovery_tab', lambda *_: 'writer')
    for name in ('_restart_idle_app_chrome', '_close_unused_recovery_tab', 'launch_profile_chrome'):
        monkeypatch.setattr(session, name, MagicMock(side_effect=AssertionError(name)))
    with pytest.raises(session.BrowserConnectionError, match='기존 Chrome과 탭을 유지'):
        with session.chrome_session(pw, tmp_path, recovery_tab_url='about:blank#naver-draft-idle'):
            pytest.fail('unexpected connection')


def test_reuse_parked_writer_in_chromium(session, tmp_path):
    from playwright.sync_api import sync_playwright

    marker = 'about:blank#naver-draft-idle'
    with sync_playwright() as pw:
        if not Path(pw.chromium.executable_path).exists():
            pytest.skip('local Chromium unavailable')
        original = pw.chromium.launch_persistent_context(
            tmp_path, headless=True, args=['--remote-debugging-port=0'])
        try:
            old = original.pages[0]
            old.set_content('<input value="unsaved">')
            writer = original.new_page()
            writer.goto(marker)
            endpoint = session.chrome_endpoint(tmp_path)
            target = session._idle_draft_target(endpoint, marker)
            assert target
            for _ in range(2):
                with session.chrome_session(pw, tmp_path, recovery_tab_url=marker) as ctx:
                    assert [p.url for p in ctx.pages] == [marker]
                    tab = ctx.pages[0]
                    tab.bring_to_front()
                    tab.goto('data:text/html,draft')
                    assert session._idle_draft_target(endpoint, marker) is None
                    tab.goto(marker)
                assert session._idle_draft_target(endpoint, marker) == target
            assert old.input_value('input') == 'unsaved'
            assert len(original.pages) == 2
        finally:
            original.close()


def test_recovery_isolates_existing_tabs_in_chromium(session, tmp_path):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        if not Path(pw.chromium.executable_path).exists():
            pytest.skip('local Chromium unavailable')
        original = pw.chromium.launch_persistent_context(
            tmp_path, headless=True, args=['--remote-debugging-port=0'])
        try:
            old = original.pages[0]
            old.set_content('<input>')
            old.fill('input', 'unsaved')
            endpoint = session.chrome_endpoint(tmp_path)
            def connect(url, **kwargs):
                if url == endpoint:
                    raise TimeoutError()
                return pw.chromium.connect_over_cdp(url, **kwargs)

            proxy = types.SimpleNamespace(chromium=types.SimpleNamespace(connect_over_cdp=connect))
            marker = 'about:blank#naver-draft-isolated'
            with session.chrome_session(proxy, tmp_path, restart_if_idle=True,
                                        recovery_tab_url=marker) as ctx:
                ctx.set_default_timeout(3000)
                assert [p.url for p in ctx.pages] == [marker]
                check = ctx.new_page()
                check.goto('data:text/html,auth')
                check.close()
                ctx.pages[0].goto('data:text/html,draft')
            assert old.input_value('input') == 'unsaved'
            assert any(p.url == 'data:text/html,draft' for p in original.pages)
        finally:
            original.close()


def test_startup_records_owner_even_when_playwright_never_attaches(session, tmp_path, monkeypatch):
    def launch(profile, *, stderr):
        (profile / 'DevToolsActivePort').write_text('1234\n/devtools/browser/new')
        return MagicMock(pid=456, poll=MagicMock(return_value=None))

    websocket = pytest.importorskip('websocket')
    socket = MagicMock()
    socket.recv.return_value = json.dumps({'id': 1, 'result': {
        'processInfo': [{'type': 'browser', 'id': 456}]}})
    monkeypatch.setattr(websocket, 'create_connection', MagicMock(return_value=socket))
    monkeypatch.setattr(session, 'launch_profile_chrome', launch)
    elapsed = 0
    monkeypatch.setattr(session.time, 'monotonic', lambda: elapsed)
    monkeypatch.setattr(session.time, 'sleep', lambda _: None)

    owner_path = tmp_path / session.CHROME_OWNER_FILENAME

    def connect(*args, **kwargs):
        nonlocal elapsed
        assert json.loads(owner_path.read_text())['pid'] == 456
        elapsed += 1
        raise TimeoutError

    playwright = types.SimpleNamespace(chromium=types.SimpleNamespace(connect_over_cdp=connect))
    with pytest.raises(session.BrowserConnectionError, match='준비 시간이 초과'):
        with session.chrome_session(playwright, tmp_path, ready_timeout=2):
            pytest.fail('must not authenticate')
    websocket.create_connection.assert_called_once()

def test_auth_server_redirect_even_with_cookie(session):
    ctx = MagicMock(); page = ctx.new_page.return_value
    ctx.cookies.return_value = [{'name':'NID_AUT','value':'fake'}]
    page.url = session.NIDLOGIN_URL; page.frames = []
    assert session.verify_chrome_auth(ctx) is False
    with pytest.raises(session.LoginFailedError):
        session.require_chrome_auth(ctx)

def test_auth_http_error_is_unknown(session):
    ctx = MagicMock(); ctx.new_page.return_value.goto.return_value.ok = False
    with pytest.raises(session.SessionVerificationError) as exc:
        session.verify_chrome_auth(ctx)
    assert session.result_code(exc.value) == 3

@pytest.mark.parametrize('keep_page', [False, True])
def test_auth_positive_editor(session, keep_page):
    ctx = MagicMock(); page=ctx.new_page.return_value
    page.url='https://blog.naver.com/test/postwrite'
    page.locator.return_value.count.return_value=0
    frame=MagicMock();frame.url=page.url;frame.locator.return_value.count.return_value=1
    page.frames=[frame];ctx.cookies.return_value=[{'name':'NID_AUT','value':'fake'}]
    assert session.verify_chrome_auth(ctx, keep_page=keep_page)
    assert page.close.call_count == (0 if keep_page else 1)


def test_explicit_login_keeps_verified_editor(session):
    ctx = MagicMock(); page = ctx.new_page.return_value
    page.url = 'https://blog.naver.com/test/postwrite'
    page.locator.return_value.count.return_value = 0
    frame = MagicMock(); frame.url = page.url
    frame.locator.return_value.count.return_value = 1
    page.frames = [frame]
    ctx.cookies.return_value = [{'name': 'NID_AUT', 'value': 'fake'}]
    session.require_chrome_auth(ctx, interactive=True)
    page.close.assert_not_called()
    ctx.new_page.assert_called_once()

def test_connection_error_separate_code(session):
    assert session.result_code(session.BrowserConnectionError()) == 8
    assert session.result_code(session.ProfileLockError()) == 5

def test_closed_manual_window_not_success(session, monkeypatch):
    ctx=MagicMock();ctx.new_page.return_value.is_closed.return_value=True
    monkeypatch.setattr(session,'verify_chrome_auth',lambda c, **kwargs:False)
    with pytest.raises(session.LoginFailedError):session.require_chrome_auth(ctx,interactive=True)

@pytest.mark.parametrize('exit_code, expected', [(21, 5), (1, 8)])
def test_launch_exit_classification(session, tmp_path, monkeypatch, exit_code, expected):
    process = MagicMock(); process.poll.return_value = exit_code
    monkeypatch.setattr(session, 'launch_profile_chrome', lambda p, **kwargs: process)
    with pytest.raises(session.SessionVerificationError) as error:
        with session.chrome_session(MagicMock(), tmp_path):
            pytest.fail('must not authenticate')
    assert session.result_code(error.value) == expected
    lock = session._ProfileLock(tmp_path); lock.close()


@pytest.mark.parametrize('exit_code', [0, 24])
def test_chrome_launcher_handoff_waits_for_endpoint(session, tmp_path, monkeypatch, exit_code):
    connection_file = tmp_path / 'DevToolsActivePort'
    launch = MagicMock(return_value=MagicMock(poll=MagicMock(return_value=exit_code)))
    monkeypatch.setattr(session, 'launch_profile_chrome', launch)
    monkeypatch.setattr(session.time, 'sleep', lambda _: connection_file.write_text('1234\n/devtools/browser/id'))
    pw = MagicMock()
    with session.chrome_session(pw, tmp_path):
        pw.chromium.connect_over_cdp.assert_called_once()
    launch.assert_called_once()


def test_startup_diagnostic_keeps_chrome_stderr_private(session, tmp_path, monkeypatch, capsys):
    def launch(profile, *, stderr):
        stderr.write(b'Access is denied: PRIVATE_PROFILE_DATA')
        stderr.flush()
        return MagicMock(poll=MagicMock(return_value=1))

    monkeypatch.setattr(session, 'launch_profile_chrome', launch)
    with pytest.raises(session.BrowserConnectionError):
        with session.chrome_session(MagicMock(), tmp_path):
            pytest.fail('must not authenticate')
    output = capsys.readouterr().out
    assert 'Chrome 시작 종료 코드=1' in output
    assert '파일 또는 실행 권한 거부' in output
    assert 'PRIVATE_PROFILE_DATA' not in output

def test_navigation_timeout_is_not_expiration(session):
    ctx=MagicMock();ctx.new_page.return_value.goto.side_effect=TimeoutError()
    with pytest.raises(session.SessionVerificationError) as error:
        session.verify_chrome_auth(ctx)
    assert session.result_code(error.value)==3

def test_cancel_releases_lock(session,tmp_path):
    (tmp_path/'DevToolsActivePort').write_text('1234\n/devtools/browser/id')
    with pytest.raises(KeyboardInterrupt):
        with session.chrome_session(MagicMock(),tmp_path):
            raise KeyboardInterrupt()
    lock=session._ProfileLock(tmp_path);lock.close()

@pytest.mark.parametrize('authenticated,cookie,success',[(False,False,True),(True,True,False),(False,True,False)])
def test_logout_verifies_server_and_cookie(session,monkeypatch,authenticated,cookie,success):
    ctx=MagicMock()
    monkeypatch.setattr(session,'verify_chrome_auth',lambda c:authenticated)
    monkeypatch.setattr(session,'_has_auth_cookie',lambda c:cookie)
    if success:
        session.logout_chrome_auth(ctx)
    else:
        with pytest.raises(session.SessionVerificationError):session.logout_chrome_auth(ctx)
    assert 'nidlogin.logout' in ctx.new_page.return_value.goto.call_args.args[0]
    ctx.clear_cookies.assert_not_called()
    ctx.close.assert_not_called()

def test_logout_http_failure_never_success(session):
    ctx=MagicMock();ctx.new_page.return_value.goto.return_value.ok=False
    with pytest.raises(session.SessionVerificationError):session.logout_chrome_auth(ctx)

def test_timeout_diagnostics_are_structural_only(session,monkeypatch,capsys):
    ctx=MagicMock();page=ctx.new_page.return_value
    page.url='https://blog.naver.com/MyBlog.naver?token=PRIVATE_QUERY'
    page.frames=[];page.locator.return_value.count.return_value=0
    ctx.cookies.return_value=[{'name':'NID_AUT','value':'PRIVATE_COOKIE'}]
    page.goto.return_value.status=200
    clock=iter([0,0,11,12]);monkeypatch.setattr(session.time,'monotonic',lambda:next(clock))
    with pytest.raises(session.SessionVerificationError):session.verify_chrome_auth(ctx)
    output=capsys.readouterr().out
    for expected in ['HTTP=200','경과=12.0초','에디터 제목 요소=0','인증 쿠키 존재=True','임시저장 버튼 미실행']:
        assert expected in output
    assert 'PRIVATE_QUERY' not in output and 'PRIVATE_COOKIE' not in output
    page.content.assert_not_called()
