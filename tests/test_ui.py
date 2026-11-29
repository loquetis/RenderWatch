"""Qt UI tests, run headless: QT_QPA_PLATFORM=offscreen python -m unittest tests.test_ui (from the renderwatch folder)."""
import os
import sys
import tempfile
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["RENDERWATCH_DATA"] = tempfile.mkdtemp(prefix="rw-ui-")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

import app as rw  # noqa: E402
import core  # noqa: E402
from fixtures import FakeComfy, T0, hist_entry, qitem, system_stats  # noqa: E402

QAPP = QApplication.instance() or QApplication([])

GPU = {"name": "NVIDIA GeForce RTX 4090", "vram_used_mb": 18734, "vram_total_mb": 24564, "temp_c": 71, "util_pct": 98,
       "power_w": 412.3, "power_limit_w": 450.0, "source": "NVML"}


def wait_for(cond, secs=8.0):
    end = time.time() + secs
    while time.time() < end:
        QAPP.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return cond()


class WindowRendering(unittest.TestCase):
    def setUp(self):
        self.w = rw.MainWindow()

    def tearDown(self):
        self.w.deleteLater()
        QApplication.sendPostedEvents(None, 0)
        del self.w

    def test_offline(self):
        m = core.Monitor(core.DEFAULTS)
        snap, _ = m.update(time.time(), False, {}, "connection refused")
        level = self.w.apply(snap, core.DEFAULTS)
        self.assertEqual(level, "offline")
        self.assertEqual(self.w.state.text(), "ComfyUI not running")
        self.assertIn("connection refused", self.w.sub.text())
        self.assertFalse(self.w.btn_stop.isEnabled())
        self.assertEqual(self.w.batch_bar.format(), "ComfyUI not running")
        self.assertIn("No NVIDIA GPU data", self.w.gpu_name.text())
        self.assertEqual(self.w.table.rowCount(), 0)

    def test_busy(self):
        m = core.Monitor(core.DEFAULTS)
        hist = {"a": hist_entry(1, "a", T0, 30), "b": hist_entry(2, "b", T0 + 40000, 5, "error", error=("KSampler", "CUDA out of memory"))}
        raw = {"queue": {"queue_running": [], "queue_pending": []}, "history": hist, "system": system_stats()}
        m.update(100, True, raw)
        raw["queue"] = {"queue_running": [[3, "r", {}, {}, []]], "queue_pending": [[4, "p", {}, {}, []]]}
        snap, _ = m.update(110, True, raw, gpu=GPU)
        level = self.w.apply(snap, core.DEFAULTS)
        self.assertEqual(level, "busy")
        self.assertEqual(self.w.state.text(), "Rendering job #3")
        self.assertEqual(self.w.v_pending.text(), "1")
        self.assertEqual(self.w.batch_bar.format(), "Batch: 0 of 2 done")
        self.assertIn("18.3 / 24.0 GB (76%)", self.w.vram.format())
        self.assertEqual(self.w.v_temp.text(), "71 °C")
        self.assertEqual(self.w.v_power.text(), "412 W / 450")
        self.assertEqual(self.w.table.rowCount(), 2)
        self.assertEqual(self.w.table.item(0, 1).text(), "✗ failed")
        self.assertIn("CUDA out of memory", self.w.table.item(0, 4).text())
        self.assertIn("ComfyUI 0.3.68", self.w.footer.text())

    def test_conflict_banner_and_hot(self):
        m = core.Monitor(core.DEFAULTS)
        raw = {"queue": {"queue_running": [], "queue_pending": []}, "history": {}, "system": None}
        snap, _ = m.update(100, True, raw, gpu=dict(GPU, temp_c=91), lms_server=True)
        level = self.w.apply(snap, core.DEFAULTS)
        self.assertEqual(level, "warn")
        self.assertFalse(self.w.banner.isHidden())
        self.assertIn("LM Studio server (port 1235)", self.w.banner.text())
        self.assertIn("ff7b72", self.w.v_temp.styleSheet())
        snap, _ = m.update(103, True, raw)
        self.w.apply(snap, core.DEFAULTS)
        self.assertTrue(self.w.banner.isHidden())

    def test_idle_autostop_text(self):
        m = core.Monitor(dict(core.DEFAULTS, autostop_enabled=True, autostop_minutes=15))
        raw = {"queue": {"queue_running": [], "queue_pending": []}, "history": {}, "system": None}
        m.update(100, True, raw)
        snap, _ = m.update(160, True, raw)
        self.w.apply(snap, core.DEFAULTS)
        self.assertEqual(self.w.state.text(), "ComfyUI idle")
        self.assertIn("auto-stop in 14m 00s", self.w.sub.text())


class SettingsDialogTests(unittest.TestCase):
    def test_bad_url_rejected(self):
        d = rw.SettingsDialog(core.DEFAULTS)
        d.url.setText("ftp://nope")
        d.try_accept()
        self.assertIn("http", d.err.text())
        self.assertEqual(d.result(), 0)

    def test_autostop_needs_confirm(self):
        d = rw.SettingsDialog(core.DEFAULTS)
        d.auto.setChecked(True)
        orig = QMessageBox.question
        try:
            QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.No)
            d.try_accept()
            self.assertFalse(d.s["autostop_enabled"], "No keeps auto-stop off")
            QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
            d.try_accept()
            self.assertTrue(d.s["autostop_enabled"])
        finally:
            QMessageBox.question = orig

    def test_autostop_remote_refused(self):
        d = rw.SettingsDialog(core.DEFAULTS)
        d.url.setText("http://192.168.1.9:8188")
        d.auto.setChecked(True)
        d.try_accept()
        self.assertIn("only works", d.err.text())


class EndToEnd(unittest.TestCase):
    """Real Controller + poller thread against a fake ComfyUI server."""

    def test_flow(self):
        f = FakeComfy()
        core.save_settings(dict(core.DEFAULTS, comfy_url=f.url, poll_seconds=1.0))
        ctl = rw.Controller(QAPP)
        alerts = []
        ctl.notify = lambda t, x, level="info": alerts.append((t, x, level))
        try:
            self.assertTrue(ctl.window.isVisible())
            self.assertTrue(wait_for(lambda: ctl.last_snap is not None and ctl.last_snap.online))
            self.assertEqual(ctl.window.state.text(), "ComfyUI idle")
            f.queue = {"queue_running": [qitem(1, "j1")], "queue_pending": [qitem(2, "j2")]}
            self.assertTrue(wait_for(lambda: ctl.last_snap.busy))
            self.assertEqual(ctl.window.state.text(), "Rendering job #1")
            f.history = {"j1": hist_entry(1, "j1", T0, 3), "j2": hist_entry(2, "j2", T0 + 4000, 2, "error", error=("SaveImage", "disk full"))}
            f.queue = {"queue_running": [], "queue_pending": []}
            self.assertTrue(wait_for(lambda: len(alerts) >= 2))
            titles = [a[0] for a in alerts]
            self.assertIn("ComfyUI job failed", titles)
            self.assertIn("Render batch finished", titles)
            # ComfyUI goes away -> clear offline state, no crash
            f.close()
            self.assertTrue(wait_for(lambda: not ctl.last_snap.online, 10))
            self.assertEqual(ctl.window.state.text(), "ComfyUI not running")
        finally:
            ctl.shutdown()
            QApplication.sendPostedEvents(None, 0)

    def test_single_instance_socket(self):
        a = rw.SingleInstance(); a.server_name += "-test%d" % os.getpid()
        self.assertTrue(a.acquire())
        shown = []
        a.listen(lambda: shown.append(1))
        b = rw.SingleInstance(); b.server_name = a.server_name
        if os.name != "nt":
            self.assertFalse(b.acquire())
        self.assertTrue(b.notify_running())
        self.assertTrue(wait_for(lambda: shown))


if __name__ == "__main__":
    unittest.main()
