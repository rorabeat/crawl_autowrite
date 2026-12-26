"""Keyword API settings and independent background connection checks."""

from threading import Event

from PySide6.QtCore import Qt, QThread, Slot
from PySide6.QtWidgets import (
    QFormLayout, QGridLayout, QGroupBox, QLabel, QLineEdit, QMessageBox,
    QPushButton, QVBoxLayout, QWidget,
)

from source.keyword import credentials


_CHECK_RESULTS = {
    'success': '연결 확인 성공',
    'missing': '미설정',
    'authentication': '인증 실패',
    'rate_limit': '호출 제한',
    'network': '네트워크 오류',
    'cancelled': '연결 확인 중지됨',
    'server': 'API 서버 오류',
    'request': 'API 요청 실패',
    'response': 'API 응답 오류',
}


def check_connection(service, values, cancel_event):
    from source.keyword.clients import check_connection as check_api

    return check_api(service, values, cancel_event)


class _ConnectionCheck(QThread):
    def __init__(self, service, values, parent):
        super().__init__(parent)
        self.service = service
        self.values = values
        self.cancel_event = Event()
        self.result = 'request'

    def run(self):
        try:
            self.result = check_connection(self.service, self.values, self.cancel_event)
        except Exception:
            # Diagnostic messages from the transport can include credential data.
            self.result = 'request'
        finally:
            self.values = None


class _CredentialGroup(QGroupBox):
    def __init__(self, title, service, parent):
        super().__init__(title, parent)
        self.service = service
        self.fields = credentials.FIELDS[service]
        self.worker = None
        self.inputs = []
        self._loaded_values = ('',) * len(self.fields)

        layout = QVBoxLayout(self)
        fields = QFormLayout()
        for label, _, _ in self.fields:
            field = QLineEdit()
            field.setEchoMode(QLineEdit.EchoMode.Password)
            field.setInputMethodHints(Qt.InputMethodHint.ImhSensitiveData |
                                      Qt.InputMethodHint.ImhNoPredictiveText)
            field.textChanged.connect(self._invalidate_check)
            fields.addRow(label, field)
            self.inputs.append(field)
        layout.addLayout(fields)

        buttons = QGridLayout()
        self.visibility_button = QPushButton('표시')
        self.visibility_button.setCheckable(True)
        self.visibility_button.toggled.connect(self._set_visible)
        self.check_button = QPushButton('연결 확인')
        self.check_button.clicked.connect(self._check)
        self.save_button = QPushButton('저장')
        self.save_button.clicked.connect(self._save)
        self.delete_button = QPushButton('삭제')
        self.delete_button.clicked.connect(self._delete)
        buttons.addWidget(self.visibility_button, 0, 0)
        buttons.addWidget(self.check_button, 0, 1)
        buttons.addWidget(self.save_button, 1, 0)
        buttons.addWidget(self.delete_button, 1, 1)
        layout.addLayout(buttons)

        self.source_status = QLabel()
        self.status = QLabel()
        for label in (self.source_status, self.status):
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(label)
        self.delete_button.setEnabled(False)

    def refresh_source_status(self, *, replace_inputs=False):
        saved = values = None
        try:
            saved = credentials.read_saved(self.service)
            if saved is not None:
                values = saved
                source = '.env 사용 중'
            elif (values := credentials.environment_credentials(self.service)) is not None:
                source = '환경변수 또는 크롤러 설정 사용 중'
            elif (values := credentials.read_legacy_saved(self.service)) is not None:
                source = '이전에 저장한 Windows 자격 증명 사용 중'
            else:
                source = '미설정'
        except credentials.CredentialStoreError:
            source = 'API 설정을 읽지 못했습니다.'
        self.delete_button.setEnabled(saved is not None)
        self.source_status.setText(source)
        if replace_inputs or self._entered_values() == self._loaded_values:
            self._loaded_values = values if values is not None else ('',) * len(self.inputs)
            for field, value in zip(self.inputs, self._loaded_values):
                if field.text() != value:
                    field.setText(value)

    def _set_visible(self, visible):
        mode = QLineEdit.EchoMode.Normal if visible else QLineEdit.EchoMode.Password
        for field in self.inputs:
            field.deselect()
            field.setEchoMode(mode)
        self.visibility_button.setText('숨김' if visible else '표시')

    def mask_inputs(self):
        self.visibility_button.setChecked(False)

    def _invalidate_check(self):
        if self.worker is not None:
            self.worker.cancel_event.set()
        self.status.clear()

    def _entered_values(self):
        return tuple(field.text() for field in self.inputs)

    def _check(self):
        if self.worker is not None:
            return
        entered = self._entered_values()
        try:
            if any(entered):
                values = credentials.validate_credentials(self.service, entered)
            else:
                values = credentials.load_credentials(self.service)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        except credentials.CredentialStoreError:
            self.status.setText('API 설정을 읽지 못했습니다.')
            return
        if values is None:
            self.status.setText('미설정')
            return
        args = {field[1]: value for field, value in zip(self.fields, values)}
        self.worker = _ConnectionCheck(self.service, args, self)
        self.worker.finished.connect(self._check_finished)
        self.check_button.setEnabled(False)
        self.status.setText('연결 확인 중…')
        self.worker.start()

    @Slot()
    def _check_finished(self):
        worker = self.worker
        self.worker = None
        self.check_button.setEnabled(True)
        if not worker.cancel_event.is_set():
            self.status.setText(_CHECK_RESULTS.get(worker.result, 'API 요청 실패'))
        worker.deleteLater()

    def _save(self):
        self._invalidate_check()
        try:
            credentials.save_credentials(self.service, self._entered_values())
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        except credentials.CredentialStoreError:
            self.status.setText('저장 실패. 기존 설정이 유지됩니다.')
            return
        self.mask_inputs()
        self.refresh_source_status(replace_inputs=True)
        self.status.clear()

    def _delete(self):
        answer = QMessageBox.question(
            self, '저장된 API 설정 삭제', f'.env에서 {self.title()} 설정을 삭제할까요?',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._invalidate_check()
        try:
            credentials.delete_credentials(self.service)
        except credentials.CredentialStoreError:
            self.status.setText('삭제 실패. 기존 설정이 유지됩니다.')
            return
        self.mask_inputs()
        self.refresh_source_status(replace_inputs=True)
        self.status.setText('.env에서 설정을 삭제했습니다.')


class KeywordSettings(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        title = QLabel('키워드 분석 API')
        title.setStyleSheet('font-size: 16px; font-weight: bold')
        layout.addWidget(title)
        self.groups = {
            'search': _CredentialGroup('NAVER API HUB 블로그 검색', 'search', self),
            'ad': _CredentialGroup('네이버 검색광고', 'ad', self),
        }
        for group in self.groups.values():
            layout.addWidget(group)

    def showEvent(self, event):
        for group in self.groups.values():
            group.refresh_source_status()
        super().showEvent(event)

    def hideEvent(self, event):
        for group in self.groups.values():
            group.mask_inputs()
        super().hideEvent(event)

    def active_workers(self):
        return [group.worker for group in self.groups.values()
                if group.worker is not None and group.worker.isRunning()]

    def cancel_checks(self):
        for worker in self.active_workers():
            worker.cancel_event.set()
