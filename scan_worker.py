import time
import traceback

from PySide6.QtCore import QObject, QThread, Qt, Signal, Slot

from desktop_scanner import scan_desktop


class _ScanThread(QThread):
    def __init__(self, snapshot, force, parent):
        super().__init__(parent)
        self.snapshot = snapshot
        self.force = force
        self.result = None
        self.bindings = {}
        self.recovery_items = []
        self.error = ""
        self.elapsed_ms = 0.0

    def run(self):
        start = time.perf_counter()
        try:
            self.result = scan_desktop(
                self.snapshot, binding_updates=self.bindings, recovery_items=self.recovery_items,
                cancelled=self.isInterruptionRequested,
            )
        except Exception:
            self.error = traceback.format_exc()
        finally:
            self.elapsed_ms = (time.perf_counter() - start) * 1000


class DesktopScanQueue(QObject):
    """Run one scan at a time and retain the latest request while it runs."""

    completed = Signal(object, dict, bool, float, list)
    failed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._worker = None
        self._pending = None
        self._closed = False

    def request(self, snapshot, force=False):
        if self._closed:
            return
        if self._worker is not None:
            previous_force = self._pending[1] if self._pending is not None else self._worker.force
            self._pending = snapshot, force or previous_force
            return
        worker = self._worker = _ScanThread(snapshot, force, self)
        worker.finished.connect(self._on_finished, Qt.QueuedConnection)
        worker.start()

    @Slot()
    def _on_finished(self):
        worker, self._worker = self._worker, None
        if worker is None:
            return
        worker.deleteLater()
        pending, self._pending = self._pending, None
        if worker.error:
            self.failed.emit(worker.error)
        if pending is not None:
            self.request(*pending)
        elif worker.result is not None:
            self.completed.emit(worker.result, worker.bindings, worker.force, worker.elapsed_ms, worker.recovery_items)

    @Slot()
    def stop(self):
        self._closed = True
        self._pending = None
        worker, self._worker = self._worker, None
        if worker is not None:
            worker.requestInterruption()
            worker.wait()
            worker.deleteLater()
