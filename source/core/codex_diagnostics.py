"""Summarize Codex CLI events without recording prompts or generated text."""

import json
import os
import re
from collections.abc import Callable
from datetime import date
from pathlib import Path
from time import monotonic


_ERROR_TYPES = (
    ("인증 오류", r"\b(?:401|403) (?:unauthorized|forbidden)\b|authentication (?:failed|required)|token refresh failed"),
    ("사용량 제한", r"\b429 too many requests\b|rate limit|usage limit|quota exceeded"),
    ("연결 오류", r"connection (?:refused|reset|closed|failed)|network (?:error|unreachable)|"
                  r"failed to (?:connect|lookup address)|dns (?:error|lookup failed)|"
                  r"stream disconnected|error sending request|os error 10013|"
                  r"\b(?:econnrefused|econnreset|etimedout|enotfound)\b"),
    ("시간 초과", r"timed out|timeout"),
    ("권한 오류", r"permission denied|access is denied|sandbox (?:denied|violation)"),
    ("서비스 오류", r"\b(?:500 internal server error|502 bad gateway|503 service unavailable|504 gateway timeout)\b"),
)
_TOOL_LABELS = {
    "command_execution": "명령 실행",
    "mcp_tool_call": "MCP 도구",
    "file_change": "파일 변경",
    "web_search": "웹 검색",
}
_SESSION_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)
_INTERRUPTED_TOOL = re.compile(r"\baborted by user(?: after [\d.]+s)?\b", re.I)


class CodexDiagnostics:
    def __init__(self, report: Callable[[str], None]):
        self.report = report
        self.error_type = None
        self.turn_failed = False
        self.turn_completed = False
        self.turn_started = False
        self.session_id = None
        self.session_date = date.today()
        self.active_tools = {}

    def finish(self, exit_code, *, termination):
        if exit_code == 0 and self.turn_completed and not self.turn_failed:
            return
        turn = ("실패" if self.turn_failed else "완료" if self.turn_completed else
                "완료 이벤트 없음" if self.turn_started else "시작 이벤트 없음")
        active = ", ".join(f"{label} ({monotonic() - started:.2f}초)"
                           for label, started in self.active_tools.values())
        self.report(f"Codex 종료 진단 — {termination} · 턴={turn} · 진행 중 도구={active or '없음'}")
        if self.session_id and self.turn_started and not self.turn_completed and not self.turn_failed:
            self._report_session_interruption()

    def _report_session_interruption(self):
        # The CLI JSON stream can close before emitting a terminal turn event.
        # Read only this session's tail and emit fixed labels, never transcript text.
        home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        day = home / "sessions" / self.session_date.strftime("%Y/%m/%d")
        try:
            path = next(day.glob(f"rollout-*-{self.session_id}.jsonl"), None)
            if path is None:
                self.report("Codex 세션 기록 파일 미확인")
                return
            with path.open("rb") as stream:
                size = stream.seek(0, os.SEEK_END)
                stream.seek(max(0, size - 256 * 1024))
                lines = stream.read(256 * 1024).splitlines()
        except OSError as exc:
            self.report(f"Codex 세션 기록 읽기 실패 ({type(exc).__name__})")
            return
        interrupted_tool = False
        interrupted_turn = False
        for line in reversed(lines):
            try:
                event = json.loads(line)
            except (ValueError, RecursionError):
                continue
            payload = event.get("payload") if isinstance(event, dict) else None
            if not isinstance(payload, dict):
                continue
            if payload.get("type") == "task_started":
                break
            if payload.get("type") == "turn_aborted" and payload.get("reason") == "interrupted":
                interrupted_turn = True
            if payload.get("type") in ("custom_tool_call_output", "function_call_output"):
                output = payload.get("output")
                if isinstance(output, str) and _INTERRUPTED_TOOL.fullmatch(output.strip()):
                    interrupted_tool = True
        if interrupted_tool:
            self.report("Codex 세션 기록 — 도구 중단 메시지(aborted by user)")
        if interrupted_turn:
            self.report("Codex 세션 기록 — 턴 중단(interrupted) · 신호 발신자 미기록")
        if not interrupted_tool and not interrupted_turn:
            self.report("Codex 세션 기록 — 중단 이벤트 미확인")

    def _error(self, message, fallback):
        category = fallback
        detail = ""
        if isinstance(message, str):
            category = next(
                (label for label, pattern in _ERROR_TYPES if re.search(pattern, message, re.I)),
                fallback,
            )
            socket_code = re.search(r"\bos error (10013|10054|10060|10061)\b", message, re.I)
            if socket_code:
                detail = f" · Windows 소켓 오류 {socket_code[1]}"
        if category != fallback:
            self.error_type = category
        self.report(f"Codex {category}{detail}")

    def capture(self, line: str, is_stderr: bool):
        if is_stderr:
            retry = re.search(r"\breconnecting(?:\.\.\.)?\s+(\d{1,3})/(\d{1,3})\b", line, re.I)
            if retry:
                self.report(f"Codex 재연결 시도 {retry[1]}/{retry[2]}")
            elif re.search(r"\b(?:error|warn(?:ing)?)\b|^\s*failed to", line, re.I):
                self._error(line, "표준오류 메시지 감지")
            return

        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            return
        if not isinstance(event, dict):
            return
        kind = event.get("type")
        if kind == "thread.started":
            thread_id = event.get("thread_id")
            if isinstance(thread_id, str) and _SESSION_ID.fullmatch(thread_id):
                self.session_id = thread_id
                self.session_date = date.today()
            suffix = f" · 세션 ID={self.session_id}" if self.session_id else ""
            self.report(f"Codex 세션 시작{suffix}")
        elif kind == "turn.started":
            self.turn_started = True
            self.report("Codex 처리 시작")
        elif kind == "turn.completed":
            self.turn_completed = True
            self.report("Codex 처리 완료")
        elif kind == "turn.failed":
            self.turn_failed = True
            error = event.get("error")
            self._error(error.get("message") if isinstance(error, dict) else error, "처리 실패")
        elif kind == "error":
            message = event.get("message")
            retry = re.search(r"\breconnecting(?:\.\.\.)?\s+(\d{1,3})/(\d{1,3})\b", message, re.I) if isinstance(message, str) else None
            if retry:
                self.report(f"Codex 재연결 시도 {retry[1]}/{retry[2]}")
            else:
                self._error(message, "오류 이벤트 감지")
        elif kind in ("item.started", "item.completed"):
            item = event.get("item")
            if not isinstance(item, dict) or not isinstance(item.get("type"), str):
                return
            label = _TOOL_LABELS.get(item["type"])
            if label is None:
                return
            rc = item.get("exit_code")
            item_id = item.get("id")
            key = item_id if isinstance(item_id, str) else item["type"]
            if kind == "item.started":
                self.active_tools[key] = (label, monotonic())
                self.report(f"Codex {label} 시작")
            else:
                self.active_tools.pop(key, None)
                if type(rc) is int:
                    self.report(f"Codex {label} 종료 코드 {rc}")
                    output = item.get("aggregated_output")
                    if rc != 0 and isinstance(output, str):
                        self._report_command_failure(output)
                else:
                    status = "실패" if item.get("status") == "failed" or item.get("success") is False else "종료"
                    self.report(f"Codex {label} {status}")

    def _report_command_failure(self, output):
        if not re.search(r"cannot find path|does not exist|no such file|찾을 수 없습니다", output, re.I):
            return
        missing = sorted(set(re.findall(r"memory-bank[/\\](handoff(?:-followup)?\.md)\b", output, re.I)))
        detail = f" ({', '.join('memory-bank/' + name for name in missing)})" if missing else ""
        self.report(f"Codex 내부 명령 오류 — 파일 경로 없음{detail}")
