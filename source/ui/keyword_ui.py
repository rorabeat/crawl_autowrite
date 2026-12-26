"""Keyword discovery and saved-keyword tools for the desktop app."""

import csv
import sqlite3
from collections import Counter, deque
from pathlib import Path
from threading import Event

from PySide6.QtCore import QSignalBlocker, QThread, QTimer, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from source.keyword import ai, analysis, credentials
from source.keyword.clients import ApiError
from source.keyword.storage import KeywordPreferences, KeywordStorage, load_preferences, save_preferences


_API_FIELDS = {
    "search": ("client_id", "client_secret"),
    "ad": ("customer_id", "api_key", "secret_key"),
}
_SERVICES = {"search": "NAVER API HUB 블로그 검색", "ad": "네이버 검색광고"}
_ERRORS = {
    "authentication": "API 인증 실패",
    "rate_limit": "API 호출 제한",
    "network": "네트워크 오류",
    "server": "API 서버 오류",
    "request": "API 요청 오류",
    "response": "API 응답 오류",
    "page_limit": "조회 한도 도달",
    "invalid_data": "날짜 또는 링크가 누락된 결과",
}
_STATUS = {"complete": "완료", "incomplete": "불완전", "error": "실패"}
_HEADERS = ("선택", "키워드", "월간 검색량", "상위 10개 직접 경쟁", "7일 발행", "30일 발행", "경쟁률",
            "7일 제목 일치", "30일 제목 일치")
_KEY_ROLE = Qt.ItemDataRole.UserRole


class KeywordWorker(QThread):
    result_ready = Signal(int, object)
    direct_ready = Signal(int, str, int, int, int)
    progress = Signal(int, int, int)
    stage = Signal(int, str)

    def __init__(self, run_id, term, values, maximum_volume, ai_model, parent, *, guidance=""):
        super().__init__(parent)
        self.run_id = run_id
        self.term = term
        self._values = values
        self.maximum_volume = maximum_volume
        self.ai_model = ai_model
        self.guidance = guidance
        self.cancel_event = Event()
        self.error = ""

    def run(self):
        try:
            candidates = None
            if self.ai_model:
                candidates = ai.generate_candidates(self.term, self.ai_model, self.cancel_event,
                                                    guidance=self.guidance)
                self.stage.emit(self.run_id, f"AI 후보 {len(candidates)}개 · 월간 검색량 확인 중")
            results = analysis.analyze(
                self.term, self._values["search"], self._values["ad"], self.cancel_event,
                on_result=lambda result: self.result_ready.emit(self.run_id, result),
                on_progress=lambda done, total: self.progress.emit(self.run_id, done, total),
                maximum_volume=self.maximum_volume,
                candidates=candidates,
            )
            if results and not self.cancel_event.is_set():
                self._measure_competition(results)
        except ApiError as exc:
            if exc.kind == "cancelled":
                self.cancel_event.set()
            else:
                self.error = _ERRORS.get(exc.kind, "API 조회 오류")
        except ai.CandidateGenerationError as exc:
            self.error = str(exc)
        except Exception:
            self.error = "키워드 분석 오류"
        finally:
            self._values.clear()

    def _measure_competition(self, results):
        search = self._values["search"]
        model = self.ai_model or ai.DEFAULT_MODEL
        batch_size = 10
        reported_search_error = False
        for start in range(0, len(results), batch_size):
            self.stage.emit(self.run_id, f"상위 10개 직접 경쟁 확인 중 · {start}/{len(results)}개 처리")
            groups = []
            keys = []
            for result in results[start:start + batch_size]:
                if self.cancel_event.is_set():
                    return
                try:
                    posts = analysis.top_blog_snippets(result.keyword, search, self.cancel_event)
                except ApiError as exc:
                    if exc.kind == "cancelled":
                        raise
                    if not reported_search_error:
                        reason = _ERRORS.get(exc.kind, "API 조회 오류")
                        self.stage.emit(self.run_id, f"직접 경쟁 검색 실패 · {result.keyword} · {reason}")
                        reported_search_error = True
                    if exc.kind == "authentication":
                        return
                    continue
                if not posts:
                    self.direct_ready.emit(self.run_id, result.key, 0, 0, 0)
                    continue
                keys.append(result.key)
                groups.append({"keyword": result.keyword, "posts": posts})
            if not groups or self.cancel_event.is_set():
                continue
            try:
                labels = ai.classify_competitors(groups, model, self.cancel_event)
            except ai.CandidateGenerationError as exc:
                self.stage.emit(self.run_id, f"직접 경쟁 미확인 · {exc}")
                return
            if self.cancel_event.is_set():
                return
            for key, group, row in zip(keys, groups, labels):
                checked = [label if post["title"] or post["description"] else "unclear"
                           for label, post in zip(row, group["posts"])]
                self.direct_ready.emit(self.run_id, key, checked.count("direct"), len(checked), checked.count("unclear"))


def _search_label(value):
    return f"{value:,}" if isinstance(value, int) else value or "미확인"


def _monthly_cell(result):
    lower, upper = result.monthly_bounds
    if upper is None:
        return "미확인", None
    if lower == upper:
        label = _search_label(lower)
    elif result.pc == result.mobile == "< 10":
        label = "20 미만"
    elif lower == 0:
        label = f"{upper + 1:,} 미만"
    else:
        label = f"{lower:,}~{upper:,}"
    return label, (lower, upper)


def _monthly_detail(result):
    if result.search_keyword_matched is False:
        return "검색광고 응답에 일치하는 키워드가 없습니다."
    counts = f"PC {_search_label(result.pc)} · 모바일 {_search_label(result.mobile)}"
    if result.search_keyword_matched is None and result.pc is None and result.mobile is None:
        return counts + " · 미확인 사유 기록 없음"
    missing = [device for device, value in (("PC", result.pc), ("모바일", result.mobile)) if value is None]
    if missing:
        return counts + f" · {' 및 '.join(missing)} 값 누락 또는 형식 오류"
    return counts


def _count_label(value, exact, status):
    if status == "error" or value is None:
        return "미확인"
    return f"{value:,}" if exact else f"{value:,} 이상"


def _title_cell(value, exact, status):
    label = _count_label(value, exact, status)
    if status == "error" or value is None:
        return label, None
    return (label if exact else f"{label} · 판정 보류"), value


def _direct_cell(result):
    if result.direct_sample is None:
        return "미확인", None
    if result.direct_sample and result.direct_sample == result.direct_unclear:
        return "미확인", None
    label = f"{result.direct_count}/{result.direct_sample}"
    rate = result.direct_count / result.direct_sample if result.direct_sample else None
    return label, rate


def _direct_detail(result):
    label, _ = _direct_cell(result)
    if result.direct_sample is None:
        return "직접 경쟁 미확인"
    if not result.direct_sample:
        return "직접 경쟁 0/0 · 정확도순 검색 결과 없음"
    if result.direct_sample == result.direct_unclear:
        return f"직접 경쟁 미확인 · 상위 {result.direct_sample}건 모두 제목·요약 자료 부족"
    detail = f"직접 경쟁 {label} · 정확도순 제목과 요약 기준"
    if result.direct_unclear:
        detail += f" · 자료 부족 {result.direct_unclear}건"
    return detail


def _metric_cells(result):
    rate = result.competition
    return (
        _monthly_cell(result),
        _direct_cell(result),
        (_count_label(result.count_7, result.exact_7, result.status),
         result.count_7 if result.status != "error" else None),
        (_count_label(result.count_30, result.exact_30, result.status),
         result.count_30 if result.status != "error" else None),
        (f"{rate:.2f}%" if rate is not None else "미확인", rate),
        _title_cell(result.title_count_7, result.title_exact_7, result.status),
        _title_cell(result.title_count_30, result.title_exact_30, result.status),
    )


def _csv_cell(value):
    if isinstance(value, str) and (value.startswith(("\t", "\r", "\n"))
                                  or value.lstrip().startswith(("=", "+", "-", "@"))):
        return "'" + value
    return value


def write_csv(path, results):
    with open(path, "w", encoding="utf-8-sig", newline="") as output:
        writer = csv.writer(output)
        writer.writerow((*_HEADERS[1:], "직접 경쟁 자료 부족", "PC 검색량", "모바일 검색량", "조회 시각", "상태", "사유"))
        for result in results:
            values = (
                result.keyword, *(label for label, _value in _metric_cells(result)),
                result.direct_unclear if result.direct_sample is not None else "",
                _search_label(result.pc), _search_label(result.mobile), result.checked_at,
                _STATUS.get(result.status, "미확인"), _ERRORS.get(result.error, ""),
            )
            writer.writerow([_csv_cell(value) for value in values])


class _MetricItem(QTableWidgetItem):
    def __init__(self, label, value):
        super().__init__(label)
        self.value = value
        self.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

    def __lt__(self, other):
        return (self.value is None, self.value) < (other.value is None, other.value)


class KeywordPage(QWidget):
    discovery_requested = Signal()
    progress_requested = Signal()
    analysis_finished = Signal()

    def __init__(self, database: Path, enqueue_keywords, parent=None):
        super().__init__(parent)
        self._database = database
        self._preferences = Path(database).with_name("keyword_settings.json")
        preferences = load_preferences(self._preferences)
        self._enqueue_keywords = enqueue_keywords
        self._worker = None
        self._pending_terms = deque()
        self._current_counts = Counter()
        self._run_id = 0
        self._saved_mode = False
        self._results = {}
        self._saved_results = {}
        self._chosen = set()
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(50)
        self._refresh_timer.timeout.connect(self._render)

        self.term_edit = QPlainTextEdit()
        self.term_edit.setPlaceholderText("대표 키워드를 한 줄에 하나씩 입력하세요.")
        self.term_edit.setAccessibleName("대표 키워드 일괄 입력")
        self.term_edit.setFixedHeight(self.term_edit.fontMetrics().lineSpacing() * 3 + 16)
        self.term_edit.setTabChangesFocus(True)
        self.start_button = QPushButton("연관 키워드 분석")
        self.stop_button = QPushButton("중지")
        self.stop_button.setEnabled(False)
        self.resume_button = QPushButton("대기 키워드 분석 시작")
        self.resume_button.hide()
        self.pending_panel = QWidget()
        self.pending_panel.hide()
        pending_layout = QVBoxLayout(self.pending_panel)
        pending_layout.setContentsMargins(0, 0, 0, 0)
        self.pending_label = QLabel()
        self.pending_list = QPlainTextEdit()
        self.pending_list.setAccessibleName("대기 중인 대표 키워드")
        self.pending_list.setReadOnly(True)
        self.pending_list.setFixedHeight(self.pending_list.fontMetrics().lineSpacing() * 2 + 16)
        pending_layout.addWidget(self.pending_label)
        pending_layout.addWidget(self.pending_list)
        self.ai_enabled = QCheckBox("AI 후보 생성 사용")
        self.ai_enabled.setChecked(preferences.ai_enabled)
        self.ai_model = QComboBox()
        self.ai_model.addItems(ai.CODEX_MODELS)
        preferred_model = preferences.ai_model if preferences.ai_model in ai.CODEX_MODELS else ai.DEFAULT_MODEL
        self.ai_model.setCurrentText(preferred_model)
        model_label = QLabel("Codex 모델")
        model_label.setBuddy(self.ai_model)
        candidate_options = QHBoxLayout()
        candidate_options.addWidget(self.ai_enabled)
        candidate_options.addWidget(model_label)
        candidate_options.addWidget(self.ai_model, 1)
        self.ai_guidance = QPlainTextEdit()
        self.ai_guidance.setPlaceholderText("AI에 전달할 추가 요청 (선택)\n예: 아이와 갈 수 있는 체험 위주로 추천해 주세요.")
        self.ai_guidance.setAccessibleName("AI 키워드 후보 추가 요청")
        self.ai_guidance.setFixedHeight(self.ai_guidance.fontMetrics().lineSpacing() * 3 + 16)
        self.ai_guidance.setTabChangesFocus(True)
        search = QGridLayout()
        search.addWidget(self.term_edit, 0, 0, 3, 1)
        search.addWidget(self.start_button, 0, 1)
        search.addWidget(self.stop_button, 1, 1)
        search.addWidget(self.resume_button, 2, 1)
        search.setColumnStretch(0, 1)
        self.start_button.clicked.connect(self.start_analysis)
        self.stop_button.clicked.connect(self.cancel_analysis)
        self.resume_button.clicked.connect(self._resume_analysis)

        self.minimum_volume = QSpinBox()
        self.maximum_volume = QSpinBox()
        self.maximum_volume.setSpecialValueText("제한 없음")
        self.maximum_volume.setKeyboardTracking(False)
        self.maximum_volume.setToolTip("PC와 모바일 월간 검색량 합계가 이 값을 넘으면 발행량 조회를 건너뜁니다. 0은 제한 없음입니다.")
        self.maximum_publications = QSpinBox()
        self.maximum_competition = QDoubleSpinBox()
        self.only_matching = QCheckBox("조건 충족만")
        filters = QGridLayout()
        for column, (label, spin, value) in enumerate((
            ("월간 검색량 이상", self.minimum_volume, 1_000),
            ("월간 검색량 이하", self.maximum_volume, preferences.maximum_monthly_volume),
            ("30일 발행량 이하", self.maximum_publications, 100),
            ("경쟁률 이하", self.maximum_competition, 5),
        )):
            heading = QLabel(label)
            heading.setBuddy(spin)
            filters.addWidget(heading, 0, column)
            spin.setRange(0, 2_147_483_647)
            spin.setValue(value)
            spin.valueChanged.connect(self._render)
            filters.addWidget(spin, 1, column)
        self.maximum_volume.valueChanged.connect(self._save_preferences)
        self.maximum_competition.setSuffix("%")
        self.only_matching.setChecked(True)
        self.only_matching.toggled.connect(self._render)
        filters.addWidget(self.only_matching, 2, 0, 1, 4)

        self.heading = QLabel("키워드 발굴")
        self.select_all = QCheckBox("표시 결과 전체 선택")
        self.select_all.clicked.connect(self._select_visible)
        self.count_label = QLabel()
        selection = QHBoxLayout()
        selection.addWidget(self.select_all)
        selection.addStretch()
        selection.addWidget(self.count_label)
        self.table = QTableWidget(0, len(_HEADERS))
        self.table.setHorizontalHeaderLabels(_HEADERS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.verticalHeader().hide()
        for column, width in enumerate((50, 184, 105, 132, 93, 93, 93, 128, 128)):
            self.table.setColumnWidth(column, width)
        self.table.setSortingEnabled(True)
        self.table.sortItems(6, Qt.SortOrder.AscendingOrder)
        self.table.itemChanged.connect(self._change_selection)
        self.table.currentCellChanged.connect(self._show_details)
        self.details = QLabel()
        self.details.setWordWrap(True)
        self.details.setTextFormat(Qt.TextFormat.PlainText)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.feedback = QLabel()
        self.feedback.setWordWrap(True)
        self.feedback.setTextFormat(Qt.TextFormat.PlainText)
        self.save_button = QPushButton("선택 저장")
        self.queue_button = QPushButton("글쓰기 대기열에 추가")
        self.csv_button = QPushButton("CSV 저장")
        self.save_button.clicked.connect(self._save_or_delete)
        self.queue_button.clicked.connect(self._queue_selected)
        self.csv_button.clicked.connect(self._export_csv)
        actions = QGridLayout()
        actions.addWidget(self.save_button, 0, 0)
        actions.addWidget(self.queue_button, 0, 1)
        actions.addWidget(self.csv_button, 0, 2)

        content = QWidget()
        content.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        left = QVBoxLayout(content)
        left.addWidget(self.heading)
        left.addLayout(search)
        left.addWidget(self.pending_panel)
        left.addLayout(candidate_options)
        left.addWidget(self.ai_guidance)
        left.addLayout(filters)
        left.addLayout(selection)
        left.addWidget(self.table, 1)
        left.addWidget(self.details)
        left.addLayout(actions)
        left.addWidget(self.feedback)

        analysis_panel = QWidget()
        status = QVBoxLayout(analysis_panel)
        self.status_label = QLabel("대기 중")
        self.status_label.setWordWrap(True)
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 1)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("%v / %m개")
        self.progress_log = QPlainTextEdit()
        self.progress_log.setReadOnly(True)
        self.progress_log.setAccessibleName("키워드 분석 로그")
        self.progress_log.setMaximumBlockCount(200)
        progress_button = QPushButton("글쓰기 작업 진행 현황")
        progress_button.clicked.connect(self.progress_requested)
        status.addWidget(QLabel("키워드 분석"))
        status.addWidget(self.status_label)
        status.addWidget(self.progress_bar)
        status.addWidget(self.progress_log)
        status.addWidget(progress_button)
        self.writing_panel = QSplitter(Qt.Orientation.Vertical)
        self.writing_panel.addWidget(analysis_panel)
        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(content)
        split.addWidget(self.writing_panel)
        split.setSizes([700, 300])
        layout = QVBoxLayout(self)
        layout.addWidget(split)
        self.ai_enabled.toggled.connect(self._update_ai_controls)
        self.ai_enabled.toggled.connect(self._save_preferences)
        self.ai_model.currentIndexChanged.connect(self._save_preferences)
        self._update_ai_controls()
        self._render()

    def set_saved_mode(self, saved):
        if self._saved_mode != saved:
            self._chosen.clear()
            self.feedback.clear()
            self._saved_mode = saved
        if saved:
            try:
                self._saved_results = {result.key: result for result in KeywordStorage(self._database).list()}
            except (OSError, ValueError, TypeError, sqlite3.Error):
                self.feedback.setText("저장된 키워드를 불러오지 못했습니다.")
        self.heading.setText("저장된 키워드" if saved else "키워드 발굴")
        self.save_button.setText("저장 목록에서 삭제" if saved else "선택 저장")
        self._render()

    @Slot()
    def _update_ai_controls(self):
        enabled = self.ai_enabled.isChecked()
        idle = self._worker is None
        self.ai_enabled.setEnabled(idle)
        self.ai_model.setEnabled(enabled and idle)
        self.ai_guidance.setVisible(enabled)
        self.ai_guidance.setEnabled(enabled and idle)
        if not idle or self._pending_terms:
            self.start_button.setText("대기열에 추가")
        else:
            self.start_button.setText("AI 키워드 분석" if enabled else "연관 키워드 분석")

    def _update_pending(self):
        count = len(self._pending_terms)
        self.pending_label.setText(f"대기 중인 대표 키워드 · {count}개")
        self.pending_list.setPlainText("\n".join(self._pending_terms))
        self.pending_panel.setVisible(bool(count))
        self.resume_button.setVisible(bool(count) and self._worker is None)
        self._update_ai_controls()

    @Slot()
    def _save_preferences(self):
        try:
            save_preferences(self._preferences, KeywordPreferences(
                maximum_monthly_volume=self.maximum_volume.value(),
                ai_enabled=self.ai_enabled.isChecked(),
                ai_model=self.ai_model.currentText(),
            ))
        except OSError:
            self.feedback.setText("키워드 분석 설정을 파일에 저장하지 못했습니다.")

    def start_analysis(self):
        existing = {analysis.normalize(term) for term in self._pending_terms}
        if self._worker is not None:
            existing.add(analysis.normalize(self._worker.term))
        terms = []
        for line in self.term_edit.toPlainText().replace(",", "\n").splitlines():
            term = " ".join(line.split())
            key = analysis.normalize(term)
            if key and key not in existing:
                terms.append(term)
                existing.add(key)
        if not terms:
            self.feedback.setText("새 대표 키워드를 입력하세요.")
            self.term_edit.setFocus()
            return
        start_now = self._worker is None and not self._pending_terms
        values = self._analysis_values() if start_now else None
        if start_now and values is None:
            return
        if self._saved_mode:
            self.discovery_requested.emit()
            self.set_saved_mode(False)
        self._pending_terms.extend(terms)
        self.term_edit.clear()
        self.feedback.clear()
        if not start_now:
            self._update_pending()
            return
        self._results.clear()
        self._chosen.clear()
        self._render()
        self.progress_log.clear()
        self._start_next(values)

    def _analysis_values(self):
        maximum_volume = self.maximum_volume.value()
        if self.only_matching.isChecked() and 0 < maximum_volume < self.minimum_volume.value():
            self.feedback.setText("월간 검색량 상한은 최솟값 이상으로 설정하세요.")
            self.maximum_volume.setFocus()
            return
        values = {}
        missing = []
        try:
            for service, fields in _API_FIELDS.items():
                stored = credentials.load_credentials(service)
                if stored:
                    values[service] = dict(zip(fields, stored))
                else:
                    missing.append(_SERVICES[service])
        except Exception:
            self.feedback.setText("저장된 API 설정을 읽지 못했습니다. 왼쪽 설정 메뉴에서 확인하세요.")
            return
        if missing:
            self.feedback.setText(f"왼쪽 설정 메뉴에서 {', '.join(missing)} API 키를 설정하세요.")
            return
        return values

    def _resume_analysis(self):
        if self._worker is None and self._pending_terms:
            values = self._analysis_values()
            if values is None:
                return
            if self._saved_mode:
                self.discovery_requested.emit()
                self.set_saved_mode(False)
            self._start_next(values)

    def _start_next(self, values=None):
        if values is None:
            values = self._analysis_values()
            if values is None:
                self._update_pending()
                return
        self.feedback.clear()
        self._run_id += 1
        self._current_counts.clear()
        term = self._pending_terms.popleft()
        model = self.ai_model.currentText() if self.ai_enabled.isChecked() else None
        guidance = self.ai_guidance.toPlainText() if model else ""
        worker = KeywordWorker(self._run_id, term, values, self.maximum_volume.value(), model, self, guidance=guidance)
        self._worker = worker
        worker.result_ready.connect(self._accept_result)
        worker.direct_ready.connect(self._accept_direct_competition)
        worker.progress.connect(self._progress)
        worker.stage.connect(self._stage)
        worker.finished.connect(self._finish)
        self.maximum_volume.setEnabled(False)
        self._update_pending()
        self.stop_button.setEnabled(True)
        self.progress_bar.setFormat("%v / %m개")
        self.progress_bar.setRange(0, 0)
        self._set_status(f"AI 키워드 후보 생성 중 · {model}" if model else "연관 키워드 조회 중")
        worker.start()

    def active_worker(self):
        return self._worker

    def cancel_analysis(self):
        if self._worker is not None and not self._worker.cancel_event.is_set():
            self._worker.cancel_event.set()
            self.stop_button.setEnabled(False)
            self._set_status("중지 요청 중")

    def _set_status(self, text):
        if self._worker is not None:
            text = f"{self._worker.term} · {text}"
        self.status_label.setText(text)
        self.progress_log.appendPlainText(text)

    @Slot(int, str)
    def _stage(self, run_id, text):
        if self._worker is not None and run_id == self._run_id and not self._worker.cancel_event.is_set():
            self._set_status(text)

    @Slot(int, object)
    def _accept_result(self, run_id, result):
        if self._worker is not None and run_id == self._run_id:
            self._current_counts[result.status] += 1
            previous = self._results.get(result.key)
            if previous is None or previous.status != "complete" or result.status == "complete":
                self._results[result.key] = result
            if result.status in ("error", "incomplete"):
                reason = _ERRORS.get(result.error, _STATUS[result.status])
                self.progress_log.appendPlainText(f"{result.keyword} · {reason}")
            if not self._saved_mode and not self._refresh_timer.isActive():
                self._refresh_timer.start()

    @Slot(int, str, int, int, int)
    def _accept_direct_competition(self, run_id, key, count, sample, unclear):
        if self._worker is not None and run_id == self._run_id:
            result = self._results.get(key)
            if result is not None:
                result.direct_count = count
                result.direct_sample = sample
                result.direct_unclear = unclear
                if not self._saved_mode and not self._refresh_timer.isActive():
                    self._refresh_timer.start()

    @Slot(int, int, int)
    def _progress(self, run_id, done, total):
        if self._worker is None or run_id != self._run_id:
            return
        self.progress_bar.setRange(0, max(1, total))
        self.progress_bar.setValue(done)
        if not total:
            self.progress_bar.setFormat("0 / 0개")
        elif not done and not self._worker.cancel_event.is_set():
            self._set_status(f"검색량 및 발행량 조회 중 · {total}개")

    @Slot()
    def _finish(self):
        worker = self.sender()
        if worker is not self._worker or worker.run_id != self._run_id:
            return
        worker.wait()
        self.stop_button.setEnabled(False)
        if self.progress_bar.maximum() == 0:
            self.progress_bar.setRange(0, 1)
            self.progress_bar.setValue(0)
        cancelled = worker.cancel_event.is_set()
        count = sum(self._current_counts.values())
        if cancelled:
            status = f"중지됨 · {count}개 조회"
        elif worker.error:
            status = f"분석 실패 · {worker.error}"
        elif not count:
            status = "월간 검색량 상한 이내의 후보가 없습니다." if worker.maximum_volume else "결과 없음"
        else:
            errors = self._current_counts["error"]
            incomplete = self._current_counts["incomplete"]
            if errors == count:
                status = f"분석 실패 · {errors}개 조회 실패"
            elif errors or incomplete:
                status = f"일부 실패 · 실패 {errors}개, 불완전 {incomplete}개"
            else:
                status = f"완료 · {count}개 조회"
        self._set_status(status)
        self._worker = None
        self.maximum_volume.setEnabled(True)
        self._update_pending()
        self._refresh_timer.stop()
        self._render()
        worker.deleteLater()
        if self._pending_terms and not cancelled:
            self._start_next()
        if self._worker is None:
            self.analysis_finished.emit()

    def _source(self):
        return self._saved_results if self._saved_mode else self._results

    def _matches(self, result):
        if not self.only_matching.isChecked():
            return True
        lower, upper = result.monthly_bounds
        rate = result.competition_upper_bound
        maximum_volume = self.maximum_volume.value()
        return (upper is not None and rate is not None and lower >= self.minimum_volume.value()
                and (not maximum_volume or upper <= maximum_volume)
                and result.count_30 <= self.maximum_publications.value()
                and rate <= self.maximum_competition.value())

    def _render(self):
        results = [result for result in self._source().values() if self._matches(result)]
        current_row = self.table.currentRow()
        current = self.table.item(current_row, 0) if current_row >= 0 else None
        current_key = current.data(_KEY_ROLE) if current is not None else None
        self._chosen.intersection_update(result.key for result in results)
        with QSignalBlocker(self.table):
            self.table.setSortingEnabled(False)
            self.table.clearContents()
            self.table.setRowCount(len(results))
            for row, result in enumerate(results):
                check = QTableWidgetItem()
                check.setData(_KEY_ROLE, result.key)
                check.setFlags(check.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                check.setCheckState(Qt.CheckState.Checked if result.key in self._chosen else Qt.CheckState.Unchecked)
                self.table.setItem(row, 0, check)
                keyword = QTableWidgetItem(result.keyword)
                keyword.setToolTip(self._detail_text(result))
                self.table.setItem(row, 1, keyword)
                for column, (label, value) in enumerate(_metric_cells(result), start=2):
                    metric = _MetricItem(label, value)
                    if column == 2:
                        metric.setToolTip(_monthly_detail(result))
                    elif column == 3:
                        metric.setToolTip(_direct_detail(result))
                    elif column == 6 and value is None:
                        upper_rate = result.competition_upper_bound
                        if upper_rate is not None:
                            metric.setToolTip(f"월간 검색량 범위로 계산한 경쟁률 상한 · {upper_rate:.2f}%")
                    self.table.setItem(row, column, metric)
            self.table.setSortingEnabled(True)
            for row in range(self.table.rowCount()):
                if self.table.item(row, 0).data(_KEY_ROLE) == current_key:
                    self.table.setCurrentCell(row, 1)
                    break
            else:
                self.table.setCurrentCell(-1, -1)
        self._show_details(self.table.currentRow())
        self._update_selection()

    def _update_selection(self):
        rows = self.table.rowCount()
        selected = len(self._chosen)
        count = f"{rows} / {len(self._source())}개 표시 · {selected}개 선택" if rows else "표시할 키워드가 없습니다."
        self.count_label.setText(count)
        with QSignalBlocker(self.select_all):
            self.select_all.setTristate(0 < selected < rows)
            self.select_all.setCheckState(
                Qt.CheckState.Unchecked if not selected else
                Qt.CheckState.Checked if selected == rows else Qt.CheckState.PartiallyChecked
            )
        self.select_all.setEnabled(bool(rows))
        self.save_button.setEnabled(bool(selected))
        self.queue_button.setEnabled(bool(selected))
        self.csv_button.setEnabled(bool(rows))

    def _change_selection(self, item):
        if item.column() == 0:
            key = item.data(_KEY_ROLE)
            if item.checkState() == Qt.CheckState.Checked:
                self._chosen.add(key)
            else:
                self._chosen.discard(key)
            self._update_selection()

    def _select_visible(self, checked):
        self._chosen = {result.key for result in self._visible()} if checked else set()
        self._render()

    def _visible(self):
        source = self._source()
        return [source[self.table.item(row, 0).data(_KEY_ROLE)] for row in range(self.table.rowCount())]

    def _selected(self):
        return [result for result in self._visible() if result.key in self._chosen]

    @staticmethod
    def _detail_text(result):
        title_7, _ = _title_cell(result.title_count_7, result.title_exact_7, result.status)
        title_30, _ = _title_cell(result.title_count_30, result.title_exact_30, result.status)
        values = [
            _monthly_detail(result),
            _direct_detail(result),
            f"제목 일치 7일 {title_7} / 30일 {title_30}",
            f"조회 {result.checked_at}" if result.checked_at else "",
            _STATUS.get(result.status, ""),
            _ERRORS.get(result.error, ""),
        ]
        return " · ".join(filter(None, values))

    def _show_details(self, row, *_unused):
        item = self.table.item(row, 0) if row >= 0 else None
        result = self._source().get(item.data(_KEY_ROLE)) if item is not None else None
        self.details.setText(self._detail_text(result) if result is not None else "")

    def _save_or_delete(self):
        selected = self._selected()
        if not selected:
            return
        try:
            store = KeywordStorage(self._database)
            if self._saved_mode:
                keys = [result.key for result in selected]
                store.delete(keys)
                for key in keys:
                    del self._saved_results[key]
                message = f"저장 목록에서 {len(keys)}개 삭제"
            else:
                saved = store.save(selected)
                message = f"{len(saved)}개 저장 · {len(selected) - len(saved)}개 제외"
        except (OSError, ValueError, TypeError, sqlite3.Error):
            self.feedback.setText("키워드 저장 목록을 변경하지 못했습니다.")
            return
        self._chosen.clear()
        self.feedback.setText(message)
        self._render()

    def _queue_selected(self):
        selected = self._selected()
        if not selected:
            return
        result = self._enqueue_keywords([row.keyword for row in selected])
        if result is not None:
            message, retry_keys = result
            self._chosen.intersection_update(retry_keys)
            self.feedback.setText(message)
            self._render()

    def _export_csv(self):
        results = self._visible()
        if not results:
            return
        path, _ = QFileDialog.getSaveFileName(self, "현재 표시 결과 CSV 저장", "키워드.csv", "CSV (*.csv)")
        if not path:
            return
        try:
            write_csv(path, results)
            self.feedback.setText(f"{len(results)}개 키워드를 CSV로 저장했습니다.")
        except OSError:
            self.feedback.setText("CSV 파일을 저장하지 못했습니다.")
