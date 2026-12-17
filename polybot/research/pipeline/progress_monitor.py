"""
Thread-Safe 5-Second Live Progress Reporter (`progress_monitor.py`).

Runs a lightweight background daemon heartbeat thread during long-running
research stages so Kaggle notebooks emit crisp live telemetry every 5s:
- Elapsed time + UTC & IST wall-clock timestamps
- Active stage (`[1/6]`..`[6/6]`) & optional substep
- `completed / total`, percentage, throughput (`items/s`), and dynamic ETA
- Current best config ID & score seen in the active stage
- Current process RAM (`VmRSS` in GB) and CPU load average
"""
from __future__ import annotations

import datetime
import os
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Optional

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


def _read_process_rss_gb() -> Optional[float]:
    """Read current process resident memory (`VmRSS`) in GiB on Linux, with portable fallback."""
    status_path = "/proc/self/status"
    try:
        with open(status_path, "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    parts = line.split()
                    if len(parts) >= 2:
                        kb = float(parts[1])
                        return kb / (1024.0 * 1024.0)
    except OSError:
        pass
    try:
        import resource  # type: ignore

        rss = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        if rss > 0:
            # Linux returns KiB, macOS returns bytes
            div = (1024.0 * 1024.0 * 1024.0) if sys.platform == "darwin" else (1024.0 * 1024.0)
            return rss / div
    except Exception:
        pass
    return None


def _read_cpu_load_str() -> str:
    """Return 1m/5m CPU load average string on POSIX hosts, or CPU count info otherwise."""
    try:
        l1, l5, _ = os.getloadavg()
        cpus = os.cpu_count() or 1
        return f"{l1:.2f}/{l5:.2f} ({cpus}c)"
    except (AttributeError, OSError):
        return f"n/a ({os.cpu_count() or 1}c)"


def _fmt_duration(seconds: Optional[float]) -> str:
    if seconds is None or seconds < 0:
        return "--"
    sec = int(round(seconds))
    hrs, rem = divmod(sec, 3600)
    mins, s = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs}h{mins:02d}m{s:02d}s"
    if mins > 0:
        return f"{mins}m{s:02d}s"
    return f"{s}s"


class PipelineProgressTracker:
    """
    Thread-safe live progress tracker emitting periodic heartbeats via a daemon thread.

    Safe as a context manager (`with PipelineProgressTracker(...) as tracker:`) or
    via manual `.start()` / `.stop()`, guaranteeing clean thread shutdown on error.
    """

    def __init__(
        self,
        interval_sec: float = 5.0,
        sink: Optional[Callable[[str], None]] = None,
        console_interval_sec: Optional[float] = None,
        log_file: Optional[Path] = None,
    ) -> None:
        self.interval_sec = float(interval_sec)
        self._custom_sink = sink
        if console_interval_sec is not None:
            self.console_interval_sec = max(0.0, float(console_interval_sec))
        else:
            self.console_interval_sec = 0.0 if sink is not None else 45.0
        self.log_file = Path(log_file) if log_file is not None else None
        if self.log_file is not None:
            self.log_file.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

        now_mono = time.monotonic()
        self._pipeline_start_mono = now_mono
        self._stage_start_mono = now_mono
        self._last_console_emit_mono = 0.0
        self._pending_best_flush = False
        self._stage_name: str = "[0/6] Initializing"
        self._substep: str = ""
        self._unit: str = "items"
        self._completed: int = 0
        self._total: int = 0
        self._best_config_id: Optional[str] = None
        self._best_score: Optional[float] = None

    def __enter__(self) -> PipelineProgressTracker:
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.stop()

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            if self.interval_sec <= 0.0:
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run_loop,
                name="PipelineProgressHeartbeat",
                daemon=True,
            )
            self._thread.start()

    def stop(self, timeout_sec: float = 2.0) -> None:
        thread_ref: Optional[threading.Thread]
        with self._lock:
            self._stop_event.set()
            thread_ref = self._thread
            self._thread = None
        if thread_ref is not None and thread_ref.is_alive() and threading.current_thread() is not thread_ref:
            thread_ref.join(timeout=timeout_sec)

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def set_stage(
        self,
        stage_name: str,
        total: int = 0,
        unit: str = "items",
        substep: str = "",
        reset_best: bool = False,
        emit_immediately: bool = False,
    ) -> None:
        with self._lock:
            changed = (stage_name != self._stage_name)
            self._stage_name = stage_name
            self._substep = substep
            self._unit = unit or "items"
            self._completed = 0
            self._total = max(0, int(total))
            self._stage_start_mono = time.monotonic()
            if reset_best:
                self._best_config_id = None
                self._best_score = None
        if emit_immediately or changed:
            self.emit_now(force_console=True)

    def set_substep(
        self,
        substep: str,
        total: Optional[int] = None,
        completed: Optional[int] = None,
        unit: Optional[str] = None,
    ) -> None:
        with self._lock:
            self._substep = substep
            if unit is not None:
                self._unit = unit or "items"
            if total is not None:
                self._total = max(0, int(total))
            if completed is not None:
                self._completed = max(0, int(completed))
                self._stage_start_mono = time.monotonic()

    def set_total(self, total: int) -> None:
        with self._lock:
            self._total = max(0, int(total))

    def update(
        self,
        delta: int = 0,
        completed: Optional[int] = None,
        total: Optional[int] = None,
        best_config_id: Optional[str] = None,
        best_score: Optional[float] = None,
        substep: Optional[str] = None,
    ) -> None:
        with self._lock:
            if total is not None:
                self._total = max(0, int(total))
            if completed is not None:
                self._completed = max(0, int(completed))
            elif delta:
                self._completed = max(0, self._completed + int(delta))
            if substep is not None:
                self._substep = substep
            if best_config_id is not None and best_score is not None:
                if self._best_score is None or float(best_score) > self._best_score:
                    self._best_score = float(best_score)
                    self._best_config_id = str(best_config_id)
                    self._pending_best_flush = True

    def record_candidate(self, config_id: str, score: float, increment: bool = True) -> None:
        self.update(
            delta=1 if increment else 0,
            best_config_id=config_id,
            best_score=score,
        )

    def format_heartbeat(self) -> str:
        now_utc = datetime.datetime.now(tz=datetime.timezone.utc)
        now_ist = now_utc.astimezone(IST)
        utc_s = now_utc.strftime("%H:%M:%S")
        ist_s = now_ist.strftime("%H:%M:%S")

        with self._lock:
            now_mono = time.monotonic()
            elapsed_total = max(0.0, now_mono - self._pipeline_start_mono)
            elapsed_stage = max(1e-6, now_mono - self._stage_start_mono)
            stage_lbl = self._stage_name if not self._substep else f"{self._stage_name} ({self._substep})"
            done = self._completed
            tot = self._total
            unit = self._unit
            best_id = self._best_config_id
            best_sc = self._best_score

        if tot > 0:
            pct = min(100.0, (done / tot) * 100.0)
            rate = done / elapsed_stage if done > 0 else 0.0
            eta_sec = ((tot - done) / rate) if (rate > 1e-9 and done < tot) else (0.0 if done >= tot else None)
            prog_str = f"{done}/{tot} {unit} ({pct:5.1f}%) | {rate:.2f} {unit}/s | ETA {_fmt_duration(eta_sec)}"
        else:
            rate = done / elapsed_stage if done > 0 else 0.0
            prog_str = f"{done} {unit} | {rate:.2f} {unit}/s | ETA --"

        best_str = f"{best_id} ({best_sc:+.2f})" if (best_id is not None and best_sc is not None) else "n/a"
        rss_gb = _read_process_rss_gb()
        ram_str = f"{rss_gb:.2f}GB" if rss_gb is not None else "n/a"
        cpu_str = _read_cpu_load_str()

        return (
            f"[HEARTBEAT {utc_s} UTC | {ist_s} IST | +{_fmt_duration(elapsed_total)}] "
            f"{stage_lbl} | {prog_str} | best={best_str} | RAM={ram_str} | load={cpu_str}"
        )

    def _safe_write_console(self, line: str) -> None:
        if self._custom_sink is not None:
            try:
                self._custom_sink(line)
            except Exception:
                pass
            return
        try:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()
        except Exception:
            pass

    def _write_log_file(self, line: str) -> None:
        if self.log_file is None:
            return
        try:
            with self.log_file.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except Exception:
            pass

    def emit_now(self, force_console: bool = False) -> str:
        line = self.format_heartbeat()
        self._write_log_file(line)
        now_mono = time.monotonic()
        should_console = force_console
        with self._lock:
            if (
                self.console_interval_sec <= 0.0
                or self._pending_best_flush
                or self._last_console_emit_mono <= 0.0
                or (now_mono - self._last_console_emit_mono) >= self.console_interval_sec
            ):
                should_console = True
            if should_console:
                self._last_console_emit_mono = now_mono
                self._pending_best_flush = False
        if should_console:
            self._safe_write_console(line)
        return line

    def _run_loop(self) -> None:
        while not self._stop_event.wait(self.interval_sec):
            try:
                self.emit_now()
            except Exception:
                # Never allow heartbeat formatting/printing errors to crash worker thread
                pass
