from threading import Event
from unittest.mock import Mock

import pytest
from dotenv import dotenv_values
from PySide6.QtWidgets import QLineEdit, QMessageBox, QStackedWidget, QWidget

import config
from source.core import shopping_session
from source.keyword import credentials
from source.ui import keyword_settings_ui, shopping_ui


@pytest.fixture
def credential_store(monkeypatch, tmp_path):
    class Store:
        records = {}
        fail_read = False

        def read(self, target):
            if self.fail_read:
                raise credentials.CredentialStoreError('test read failure')
            return self.records.get(target)

        def write(self, target, payload):
            self.records[target] = payload

    store = Store()
    monkeypatch.setattr(credentials, '_WindowsCredentialStore', lambda: store)
    crawler_dir = tmp_path / 'crawler'
    crawler_dir.mkdir()
    monkeypatch.setattr(config, 'CRAWLER_DIR', crawler_dir)
    monkeypatch.setattr(config, 'KEYWORD_ENV_PATH', tmp_path / '.env')
    for definitions in credentials.FIELDS.values():
        for _, _, name in definitions:
            monkeypatch.delenv(name, raising=False)
    return store


def fill(group, values):
    for field, value in zip(group.inputs, values):
        field.setText(value)


def check(group, qtbot):
    group.check_button.click()
    qtbot.waitUntil(lambda: group.check_button.isEnabled())


@pytest.mark.parametrize('service,initial,replacement', [
    ('search', ('sample-client', 'sample-client-secret'), ('new-client', 'new-client-secret')),
    ('ad', ('100001', 'sample-api-key', 'sample-ad-secret'), ('100002', 'new-api-key', 'new-ad-secret')),
])
def test_register_check_reopen_replace_and_delete(
    qtbot, monkeypatch, credential_store, caplog, service, initial, replacement,
):
    checker = Mock(return_value='success')
    monkeypatch.setattr(keyword_settings_ui, 'check_connection', checker)
    first_widget = keyword_settings_ui.KeywordSettings()
    qtbot.addWidget(first_widget)
    first_widget.show()
    first = first_widget.groups[service]
    assert first.source_status.text() == '미설정'
    fill(first, initial)
    check(first, qtbot)
    assert first.status.text() == '연결 확인 성공'
    assert checker.call_args.args[:2] == (service, {
        field[1]: value for field, value in zip(credentials.FIELDS[service], initial)
    })
    assert credentials.load_credentials(service) is None
    assert not config.KEYWORD_ENV_PATH.exists()
    first.save_button.click()
    assert first.source_status.text() == '.env 사용 중'
    assert config.KEYWORD_ENV_PATH.is_file()
    assert tuple(field.text() for field in first.inputs) == initial
    assert all(field.echoMode() == QLineEdit.EchoMode.Password for field in first.inputs)

    reopened = keyword_settings_ui.KeywordSettings()
    qtbot.addWidget(reopened)
    reopened.show()
    group = reopened.groups[service]
    assert group.source_status.text() == '.env 사용 중'
    assert tuple(field.text() for field in group.inputs) == initial
    assert all(field.echoMode() == QLineEdit.EchoMode.Password for field in group.inputs)
    group.visibility_button.click()
    assert all(field.echoMode() == QLineEdit.EchoMode.Normal for field in group.inputs)
    assert credentials.load_credentials(service) == initial
    check(group, qtbot)
    assert group.status.text() == '연결 확인 성공'

    fill(group, replacement)
    assert group.status.text() == ''
    assert credentials.load_credentials(service) == initial
    with monkeypatch.context() as blocked:
        blocked.setattr(credentials.os, 'replace', Mock(side_effect=PermissionError()))
        group.save_button.click()
    assert '저장 실패' in group.status.text()
    assert credentials.load_credentials(service) == initial
    assert tuple(field.text() for field in group.inputs) == replacement
    group.save_button.click()
    assert credentials.load_credentials(service) == replacement
    assert all(field.echoMode() == QLineEdit.EchoMode.Password for field in group.inputs)

    question = Mock(return_value=QMessageBox.StandardButton.No)
    monkeypatch.setattr(QMessageBox, 'question', question)
    group.delete_button.click()
    assert credentials.load_credentials(service) == replacement
    question.return_value = QMessageBox.StandardButton.Yes
    group.delete_button.click()
    assert credentials.load_credentials(service) is None
    assert group.source_status.text() == '미설정'
    assert all(not field.text() for field in group.inputs)
    assert all(value not in caplog.text for value in (*initial, *replacement))


def test_environment_fallback_uses_one_complete_source(qtbot, monkeypatch, credential_store):
    monkeypatch.setenv('NAVER_API_HUB_CLIENT_ID', 'env-client')
    assert credentials.load_credentials('search') is None
    monkeypatch.setenv('NAVER_API_HUB_CLIENT_SECRET', 'env-secret')
    assert credentials.load_credentials('search') == ('env-client', 'env-secret')
    credentials.save_credentials('search', ('stored-client', 'stored-secret'))
    assert credentials.load_credentials('search') == ('stored-client', 'stored-secret')
    with pytest.raises(ValueError):
        credentials.save_credentials('search', ('updated-client', ''))
    assert credentials.load_credentials('search') == ('stored-client', 'stored-secret')
    widget = keyword_settings_ui.KeywordSettings()
    qtbot.addWidget(widget)
    widget.show()
    group = widget.groups['search']
    monkeypatch.setattr(QMessageBox, 'question', lambda *_: QMessageBox.StandardButton.Yes)
    group.delete_button.click()
    assert group.source_status.text() == '환경변수 또는 크롤러 설정 사용 중'
    assert credentials.load_credentials('search') == ('env-client', 'env-secret')
    assert tuple(field.text() for field in group.inputs) == ('env-client', 'env-secret')
    assert not group.delete_button.isEnabled()


def test_crawler_dotenv_is_a_whole_source_and_leaves_environment_unchanged(
    monkeypatch, credential_store,
):
    (config.CRAWLER_DIR / '.env').write_text(
        'NAVER_API_HUB_CLIENT_ID=file-id\nNAVER_API_HUB_CLIENT_SECRET=file-secret\n', encoding='utf-8',
    )
    assert credentials.load_credentials('search') == ('file-id', 'file-secret')
    assert credentials.os.getenv('NAVER_API_HUB_CLIENT_ID') is None
    assert credentials.os.getenv('NAVER_API_HUB_CLIENT_SECRET') is None
    monkeypatch.setenv('NAVER_API_HUB_CLIENT_ID', 'exported-id')
    assert credentials.load_credentials('search') is None
    monkeypatch.setenv('NAVER_API_HUB_CLIENT_SECRET', 'exported-secret')
    assert credentials.load_credentials('search') == ('exported-id', 'exported-secret')


def test_legacy_search_keys_are_ignored_and_crawler_receives_saved_hub_keys(
    credential_store,
):
    config.KEYWORD_ENV_PATH.write_text(
        'NAVER_CLIENT_ID=legacy-id\nNAVER_CLIENT_SECRET=legacy-secret\n', encoding='utf-8',
    )
    credential_store.write('crawl_autowrite/keyword-api/search', b'["legacy-id","legacy-secret"]')
    assert credentials.load_credentials('search') is None
    assert credentials.crawler_environment() is None

    credentials.save_credentials('search', ('hub-id', 'hub-secret'))
    crawler_env = credentials.crawler_environment()
    assert crawler_env['NAVER_API_HUB_CLIENT_ID'] == 'hub-id'
    assert crawler_env['NAVER_API_HUB_CLIENT_SECRET'] == 'hub-secret'
    assert credentials.os.getenv('NAVER_API_HUB_CLIENT_ID') is None


def test_existing_project_dotenv_preserves_other_entries(credential_store):
    path = config.KEYWORD_ENV_PATH
    path.write_text(
        '# existing settings\nOTHER=value\nNAVER_AD_API_KEY=old-key\n'
        'NAVER_API_HUB_CLIENT_ID=hub-id\nNAVER_API_HUB_CLIENT_SECRET=hub-secret\n',
        encoding='utf-8',
    )
    assert credentials.load_credentials('search') == ('hub-id', 'hub-secret')
    credentials.save_credentials('ad', ('123', 'ad-key', 'ad-secret'))
    assert credentials.load_credentials('ad') == ('123', 'ad-key', 'ad-secret')
    credentials.delete_credentials('ad')
    assert path.read_text(encoding='utf-8').startswith('# existing settings\n')
    assert dotenv_values(path) == {
        'OTHER': 'value',
        'NAVER_API_HUB_CLIENT_ID': 'hub-id',
        'NAVER_API_HUB_CLIENT_SECRET': 'hub-secret',
    }


@pytest.mark.parametrize('result,expected', [
    ('authentication', '인증 실패'), ('rate_limit', '호출 제한'), ('network', '네트워크 오류'),
])
def test_check_errors_and_partial_input(qtbot, monkeypatch, credential_store, result, expected):
    credentials.save_credentials('search', ('stored-client', 'stored-secret'))
    checker = Mock(return_value=result)
    monkeypatch.setattr(keyword_settings_ui, 'check_connection', checker)
    widget = keyword_settings_ui.KeywordSettings()
    qtbot.addWidget(widget)
    group = widget.groups['search']
    group.inputs[0].setText('partial-client')
    check(group, qtbot)
    checker.assert_not_called()
    assert group.status.text() == '모든 항목을 입력해 주세요.'
    group.inputs[0].clear()
    check(group, qtbot)
    assert group.status.text() == expected


def test_editing_during_check_discards_stale_result(qtbot, monkeypatch, credential_store):
    entered = Event()

    def checker(_service, _values, cancel):
        entered.set()
        cancel.wait(2)
        return 'authentication'

    monkeypatch.setattr(keyword_settings_ui, 'check_connection', checker)
    widget = keyword_settings_ui.KeywordSettings()
    qtbot.addWidget(widget)
    group = widget.groups['search']
    fill(group, ('original-client', 'original-secret'))
    group.check_button.click()
    qtbot.waitUntil(entered.is_set)
    assert widget.active_workers() == [group.worker]
    group.inputs[0].setText('edited-client')
    qtbot.waitUntil(lambda: group.check_button.isEnabled())
    assert group.status.text() == ''


def test_settings_page_hides_credentials_on_navigation_and_preserves_login(
    qtbot, monkeypatch, credential_store,
):
    stored = ('100001', 'sample-api-key', 'sample-secret')
    credentials.save_credentials('ad', stored)
    monkeypatch.setattr(shopping_session, 'load_settings', shopping_session.ShoppingSettings)
    publisher_login = Mock()
    monkeypatch.setattr(shopping_ui.ShoppingPages, 'login_publisher', publisher_login)
    pages = shopping_ui.ShoppingPages(Mock(), Mock(), Mock(), Mock())
    qtbot.addWidget(pages.page)
    stack = QStackedWidget()
    qtbot.addWidget(stack)
    stack.addWidget(pages.settings_page)
    other = QWidget()
    stack.addWidget(other)
    stack.show()
    group = pages.keyword_settings.groups['ad']
    assert tuple(field.text() for field in group.inputs) == stored
    group.inputs[1].setText('unsaved-api-key')
    assert all(field.echoMode() == QLineEdit.EchoMode.Password for field in group.inputs)
    group.visibility_button.click()
    assert all(field.echoMode() == QLineEdit.EchoMode.Normal for field in group.inputs)
    stack.setCurrentWidget(other)
    stack.setCurrentWidget(pages.settings_page)
    assert all(field.echoMode() == QLineEdit.EchoMode.Password for field in group.inputs)
    assert not group.visibility_button.isChecked()
    assert group.inputs[1].text() == 'unsaved-api-key'
    assert credentials.load_credentials('ad') == stored
    pages.publisher_login_button.click()
    publisher_login.assert_called_once()
