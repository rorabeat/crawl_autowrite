"""Run blog-style analysis as a standalone desktop operation."""

import threading
from pathlib import Path

from PySide6.QtCore import QThread, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from source.core import blog_style


class BlogStyleWorker(QThread):
    progress = Signal(str)

    def __init__(self, url: str, parent: QWidget) -> None:
        super().__init__(parent)
        self.url = url
        self.cancel_event = threading.Event()
        self.result: Path | None = None
        self.error = ""

    def run(self) -> None:
        try:
            self.result = blog_style.analyze_blog_style(
                self.url, cancel_event=self.cancel_event, on_progress=self.progress.emit
            )
        except blog_style.BlogStyleCancelled:
            self.cancel_event.set()
        except Exception as exc:
            self.error = str(exc) or "알 수 없는 오류"


class BlogStylePage(QWidget):
    file_created = Signal()
    analysis_finished = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._worker: BlogStyleWorker | None = None

        url_label = QLabel("블로그 주소")
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("https://blog.naver.com/블로그ID")
        url_label.setBuddy(self.url_edit)
        self.start_button = QPushButton("분석 시작")
        self.cancel_button = QPushButton("분석 취소")
        self.cancel_button.setEnabled(False)
        self.start_button.clicked.connect(self.start_analysis)
        self.url_edit.returnPressed.connect(self.start_analysis)
        self.cancel_button.clicked.connect(self.cancel_analysis)

        url_row = QHBoxLayout()
        url_row.addWidget(url_label)
        url_row.addWidget(self.url_edit, 1)
        url_row.addWidget(self.start_button)
        url_row.addWidget(self.cancel_button)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.hide()
        self.status_label = QLabel("공개 블로그나 게시글 주소를 입력하세요.")
        self.result_label = QLabel()
        for label in (self.status_label, self.result_label):
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
        self.result_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.progress_log = QPlainTextEdit()
        self.progress_log.setReadOnly(True)
        self.progress_log.setAccessibleName("블로그 스타일 분석 진행 로그")
        self.progress_log.hide()

        layout = QVBoxLayout(self)
        layout.addLayout(url_row)
        layout.addWidget(self.progress_bar)
        layout.addWidget(self.status_label)
        layout.addWidget(self.result_label)
        layout.addWidget(self.progress_log, 1)
        layout.addStretch()

    def start_analysis(self) -> None:
        if self._worker is not None:
            return
        url = self.url_edit.text().strip()
        self.result_label.clear()
        if not url:
            self.status_label.setText("블로그 주소를 입력하세요.")
            self.url_edit.setFocus()
            return
        worker = BlogStyleWorker(url, self)
        worker.progress.connect(self._show_progress)
        worker.finished.connect(self._finish_analysis)
        self._worker = worker
        self.url_edit.setEnabled(False)
        self.start_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.progress_bar.show()
        self.progress_log.clear()
        self.progress_log.show()
        self.status_label.setText("블로그 스타일 분석을 시작합니다.")
        self.progress_log.appendPlainText(self.status_label.text())
        worker.start()

    def active_worker(self) -> BlogStyleWorker | None:
        worker = self._worker
        return worker if worker is not None and worker.isRunning() else None

    def cancel_analysis(self) -> None:
        worker = self.active_worker()
        if worker is not None:
            worker.cancel_event.set()
            self.cancel_button.setEnabled(False)
            self.status_label.setText("분석을 취소하는 중입니다.")
            self.progress_log.appendPlainText(self.status_label.text())

    @Slot(str)
    def _show_progress(self, message: str) -> None:
        if self._worker is not None:
            self.progress_log.appendPlainText(message)
            if not self._worker.cancel_event.is_set():
                self.status_label.setText(message)

    @Slot()
    def _finish_analysis(self) -> None:
        worker = self._worker
        self._worker = None
        self.progress_bar.hide()
        self.url_edit.setEnabled(True)
        self.start_button.setEnabled(True)
        self.cancel_button.setEnabled(False)
        if worker.result is not None:
            self.status_label.setText("샘플 리뷰를 반영한 작성 지침을 만들었습니다.")
            self.result_label.setText(str(worker.result))
            self.file_created.emit()
        elif worker.cancel_event.is_set():
            self.status_label.setText("분석을 취소했습니다.")
        else:
            self.status_label.setText(f"분석 실패 · {worker.error}")
        self.progress_log.appendPlainText(self.status_label.text())
        worker.deleteLater()
        self.analysis_finished.emit()
