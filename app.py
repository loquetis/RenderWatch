"""RenderWatch: a native Windows tray app (PySide6 / Qt) that watches ComfyUI renders and the NVIDIA GPU.

Run: python app.py [--background]   (--background starts in the tray with no window)
"""
import ctypes
import logging
import os
import sys
import time
import webbrowser

from PySide6.QtCore import QMetaObject, QObject, QThread, QTimer, Qt, Signal, Slot
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QPainter, QPixmap, QBrush, QPen
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout,
                               QFrame, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu,
                               QMessageBox, QProgressBar, QPushButton, QSpinBox, QSystemTrayIcon, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget, QAbstractItemView)

import core
from core import fmt_secs

MUTEX_NAME = "Local\\RenderWatch-single-instance"
log = logging.getLogger("renderwatch")

COLORS = {"offline": "#8a8f98", "idle": "#2f81f7", "busy": "#2ea043", "warn": "#d29922", "error": "#da3633"}


# ----------------------------------------------------------------------------------------------- single instance
class SingleInstance:
    """Named mutex (Windows) + a local socket so a second launch just shows the running copy's window."""

    def __init__(self, mutex_name=MUTEX_NAME):
        self.handle = None
        self.server_name = "RenderWatch-show-" + (os.environ.get("USERNAME") or os.environ.get("USER") or "user")
        self.mutex_name = mutex_name
        self.server = None

    def acquire(self):
        """True if we are the first copy."""
        if os.name == "nt":
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateMutexW.restype = ctypes.c_void_p
            k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
            self.handle = k32.CreateMutexW(None, False, self.mutex_name)
            if ctypes.get_last_error() == 183:      # ERROR_ALREADY_EXISTS
                return False
            return True
        # elsewhere (tests / screenshots): the local socket is the lock
        sock = QLocalSocket()
        sock.connectToServer(self.server_name)
        if sock.waitForConnected(300):
            sock.abort()
            return False
        return True

    def notify_running(self):
        sock = QLocalSocket()
        sock.connectToServer(self.server_name)
        if sock.waitForConnected(1500):
            sock.write(b"show")
            sock.flush()
            sock.waitForBytesWritten(1000)
            sock.disconnectFromServer()
            return True
        return False

    def listen(self, on_show):
        QLocalServer.removeServer(self.server_name)
        self.server = QLocalServer()
        self.server.setSocketOptions(QLocalServer.UserAccessOption)
        self.server.listen(self.server_name)

        def accept():
            # any connection from another copy means "show the window"; reading the bytes is not needed (on Windows
            # the pipe can deliver the data before readyRead is connected, so waiting for it is unreliable)
            got = False
            while self.server.hasPendingConnections():
                c = self.server.nextPendingConnection()
                c.disconnected.connect(c.deleteLater)
                got = True
            if got:
                on_show()
        self.server.newConnection.connect(accept)


# ----------------------------------------------------------------------------------------------- poller thread
class Poller(QObject):
    snapshot = Signal(object, object)       # Snapshot, [Event]
    stopped = Signal(bool, str)

    def __init__(self, settings, gpu_factory=core.GpuReader):
        super().__init__()
        self.settings = core.clean_settings(settings)
        self.monitor = core.Monitor(self.settings)
        self.client = core.ComfyClient(self.settings["comfy_url"])
        self._gpu_factory = gpu_factory
        self.gpu = None
        self.timer = None
        self._tick = 0
        self._lms = (False, [])

    @Slot()
    def start(self):
        self.gpu = self._gpu_factory()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(int(self.settings["poll_seconds"] * 1000))
        self.poll()

    @Slot()
    def stop(self):
        if self.timer:
            self.timer.stop()

    @Slot(object)
    def apply_settings(self, settings):
        self.settings = core.clean_settings(settings)
        self.monitor.set_settings(self.settings)
        self.client = core.ComfyClient(self.settings["comfy_url"])
        if self.timer:
            self.timer.setInterval(int(self.settings["poll_seconds"] * 1000))
        self.poll()

    @Slot()
    def poll(self):
        try:
            online, raw, err = self.client.poll(self.settings["history_items"])
            gpu = self.gpu.read() if self.gpu else None
            if self._tick % 4 == 0:            # LM Studio check is a little heavier: every 4th poll (~10 s)
                self._lms = (core.port_open(self.settings["lmstudio_port"]), core.lmstudio_processes())
            self._tick += 1
            snap, events = self.monitor.update(time.time(), online, raw, err, gpu, *self._lms)
            self.snapshot.emit(snap, events)
        except Exception:                       # never let one bad poll kill the thread
            log.exception("poll failed")

    @Slot()
    def stop_comfy(self):
        try:
            ok, msg = core.stop_comfy(self.settings["comfy_url"])
        except Exception as e:
            log.exception("stop failed")
            ok, msg = False, "Could not stop ComfyUI: %s" % e
        log.info("stop ComfyUI: %s %s", ok, msg)
        self.monitor.reset_idle(time.time())
        self.stopped.emit(ok, msg)
        self.poll()


# ----------------------------------------------------------------------------------------------- icons
def make_icon(color, size=64, ring=None):
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QBrush(QColor("#161b22")))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(2, 2, size - 4, size - 4, size * 0.22, size * 0.22)
    # a little "eye on a film frame" mark: frame + dot
    p.setPen(QPen(QColor("#e6edf3"), size * 0.07))
    p.setBrush(Qt.NoBrush)
    p.drawRoundedRect(int(size * 0.17), int(size * 0.25), int(size * 0.66), int(size * 0.5), size * 0.08, size * 0.08)
    p.setPen(Qt.NoPen)
    p.setBrush(QBrush(QColor(color)))
    r = size * 0.17
    p.drawEllipse(int(size / 2 - r), int(size / 2 - r), int(2 * r), int(2 * r))
    if ring:
        p.setBrush(QBrush(QColor(ring)))
        p.drawEllipse(int(size * 0.66), int(size * 0.02), int(size * 0.32), int(size * 0.32))
    p.end()
    return QIcon(pm)


# ----------------------------------------------------------------------------------------------- settings dialog
class SettingsDialog(QDialog):
    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("RenderWatch settings")
        self.s = dict(settings)
        f = QFormLayout(self)
        self.url = QLineEdit(self.s["comfy_url"])
        self.poll = QDoubleSpinBox(); self.poll.setRange(1.0, 30.0); self.poll.setSingleStep(0.5); self.poll.setSuffix(" s")
        self.poll.setValue(self.s["poll_seconds"])
        self.batch = QCheckBox("When a batch finishes / the queue empties"); self.batch.setChecked(self.s["notify_batch_done"])
        self.failed = QCheckBox("When a job fails"); self.failed.setChecked(self.s["notify_failed"])
        self.lms = QCheckBox("When LM Studio runs alongside ComfyUI"); self.lms.setChecked(self.s["notify_lmstudio"])
        self.temp_on = QCheckBox("When the GPU gets hot"); self.temp_on.setChecked(self.s["notify_temp"])
        self.temp = QSpinBox(); self.temp.setRange(50, 105); self.temp.setSuffix(" °C"); self.temp.setValue(self.s["temp_alert_c"])
        self.lms_port = QSpinBox(); self.lms_port.setRange(1, 65535); self.lms_port.setValue(self.s["lmstudio_port"])
        self.auto = QCheckBox("Stop ComfyUI after it has been idle for"); self.auto.setChecked(self.s["autostop_enabled"])
        self.auto_min = QSpinBox(); self.auto_min.setRange(1, 1440); self.auto_min.setSuffix(" min"); self.auto_min.setValue(self.s["autostop_minutes"])
        self.tray = QCheckBox("Closing the window keeps RenderWatch in the tray"); self.tray.setChecked(self.s["close_to_tray"])
        f.addRow("ComfyUI URL", self.url)
        f.addRow("Check every", self.poll)
        f.addRow(QLabel("<b>Alerts</b>"))
        f.addRow(self.batch)
        f.addRow(self.failed)
        f.addRow(self.lms)
        f.addRow("LM Studio server port", self.lms_port)
        row = QHBoxLayout(); row.addWidget(self.temp_on); row.addWidget(self.temp); row.addStretch(1)
        f.addRow(row)
        f.addRow(QLabel("<b>Auto-stop</b> (off by default; only stops a ComfyUI on this PC)"))
        row2 = QHBoxLayout(); row2.addWidget(self.auto); row2.addWidget(self.auto_min); row2.addStretch(1)
        f.addRow(row2)
        f.addRow(self.tray)
        self.err = QLabel(""); self.err.setStyleSheet("color:#da3633"); f.addRow(self.err)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.try_accept); bb.rejected.connect(self.reject)
        f.addRow(bb)

    def values(self):
        return {"comfy_url": self.url.text(), "poll_seconds": self.poll.value(), "notify_batch_done": self.batch.isChecked(),
                "notify_failed": self.failed.isChecked(), "notify_lmstudio": self.lms.isChecked(),
                "notify_temp": self.temp_on.isChecked(), "temp_alert_c": self.temp.value(),
                "lmstudio_port": self.lms_port.value(), "autostop_enabled": self.auto.isChecked(),
                "autostop_minutes": self.auto_min.value(), "close_to_tray": self.tray.isChecked(),
                "history_items": self.s["history_items"]}

    def try_accept(self):
        v = self.values()
        try:
            v["comfy_url"] = core.normalize_url(v["comfy_url"])
        except ValueError as e:
            self.err.setText(str(e)); return
        if v["autostop_enabled"] and not self.s["autostop_enabled"]:
            if not core.is_local_url(v["comfy_url"]):
                self.err.setText("Auto-stop only works when ComfyUI runs on this PC (127.0.0.1 / localhost)."); return
            r = QMessageBox.question(self, "Turn on auto-stop?",
                                     "RenderWatch will shut ComfyUI down after it has been idle for %d minutes "
                                     "(you get a 30-second warning with a Cancel button first).\n\n"
                                     "Anything not saved in ComfyUI will be lost. Turn it on?" % v["autostop_minutes"],
                                     QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if r != QMessageBox.Yes:
                return
        self.s = core.clean_settings(v)
        self.accept()


# ----------------------------------------------------------------------------------------------- main window
def _stat(title):
    box = QFrame(); box.setObjectName("stat")
    v = QVBoxLayout(box); v.setContentsMargins(12, 8, 12, 8); v.setSpacing(2)
    t = QLabel(title); t.setObjectName("statTitle")
    val = QLabel("-"); val.setObjectName("statValue")
    v.addWidget(t); v.addWidget(val)
    return box, val


STYLE = """
QWidget { background:#0d1117; color:#e6edf3; font-family:'Segoe UI'; font-size:10pt; }
QGroupBox { border:1px solid #30363d; border-radius:8px; margin-top:14px; padding:10px 8px 8px 8px; font-weight:600; }
QGroupBox::title { subcontrol-origin: margin; left:10px; padding:0 4px; color:#9da7b3; }
QFrame#stat { background:#161b22; border:1px solid #30363d; border-radius:8px; }
QLabel#statTitle { color:#8b949e; font-size:8.5pt; background:transparent; }
QLabel#statValue { font-size:13pt; font-weight:600; background:transparent; }
QLabel#banner { background:#3b2e0a; color:#f2cc60; border:1px solid #9e6a03; border-radius:6px; padding:6px 10px; }
QProgressBar { border:1px solid #30363d; border-radius:5px; background:#161b22; text-align:center; height:16px; }
QProgressBar::chunk { background:#2f81f7; border-radius:4px; }
QPushButton { background:#21262d; border:1px solid #30363d; border-radius:6px; padding:5px 12px; }
QPushButton:hover { background:#30363d; }
QPushButton#danger { color:#ff7b72; }
QTableWidget { background:#0d1117; gridline-color:#21262d; border:1px solid #30363d; border-radius:6px; }
QHeaderView::section { background:#161b22; color:#9da7b3; border:none; padding:4px; }
QLineEdit, QSpinBox, QDoubleSpinBox { background:#161b22; border:1px solid #30363d; border-radius:4px; padding:3px; }
"""


class MainWindow(QWidget):
    open_settings = Signal()
    request_stop = Signal()
    quit_requested = Signal()

    def __init__(self):
        super().__init__()
        self.setWindowTitle("RenderWatch")
        self.setStyleSheet(STYLE)
        self.resize(760, 640)
        self.close_to_tray = True
        self.tray_ok = False
        self.comfy_url = core.DEFAULTS["comfy_url"]
        root = QVBoxLayout(self); root.setContentsMargins(14, 12, 14, 10)

        head = QHBoxLayout()
        self.dot = QLabel("●"); self.dot.setStyleSheet("font-size:20pt; color:%s; background:transparent" % COLORS["offline"])
        self.state = QLabel("Starting…"); self.state.setStyleSheet("font-size:15pt; font-weight:700; background:transparent")
        self.sub = QLabel(""); self.sub.setStyleSheet("color:#8b949e")
        tv = QVBoxLayout(); tv.setSpacing(0); tv.addWidget(self.state); tv.addWidget(self.sub)
        head.addWidget(self.dot); head.addLayout(tv, 1)
        self.btn_open = QPushButton("Open ComfyUI"); self.btn_open.clicked.connect(lambda: webbrowser.open(self.comfy_url))
        self.btn_settings = QPushButton("Settings"); self.btn_settings.clicked.connect(self.open_settings)
        self.btn_stop = QPushButton("Stop ComfyUI…"); self.btn_stop.setObjectName("danger"); self.btn_stop.clicked.connect(self.request_stop)
        for b in (self.btn_open, self.btn_settings, self.btn_stop):
            head.addWidget(b)
        root.addLayout(head)

        self.banner = QLabel(""); self.banner.setObjectName("banner"); self.banner.setWordWrap(True); self.banner.hide()
        root.addWidget(self.banner)

        q = QGroupBox("Queue"); ql = QVBoxLayout(q)
        grid = QGridLayout(); grid.setSpacing(8)
        b1, self.v_running = _stat("Running"); b2, self.v_pending = _stat("Pending")
        b3, self.v_elapsed = _stat("This job"); b4, self.v_avg = _stat("Avg per job"); b5, self.v_eta = _stat("Queue ETA")
        for i, b in enumerate((b1, b2, b3, b4, b5)):
            grid.addWidget(b, 0, i)
        ql.addLayout(grid)
        self.batch_bar = QProgressBar(); self.batch_bar.setFormat("No batch running")
        ql.addWidget(self.batch_bar)
        root.addWidget(q)

        g = QGroupBox("GPU"); gl = QGridLayout(g); gl.setSpacing(8)
        self.gpu_name = QLabel("-"); self.gpu_name.setStyleSheet("color:#9da7b3")
        gl.addWidget(self.gpu_name, 0, 0, 1, 4)
        gl.addWidget(QLabel("VRAM"), 1, 0); self.vram = QProgressBar(); gl.addWidget(self.vram, 1, 1, 1, 3)
        gl.addWidget(QLabel("Load"), 2, 0); self.util = QProgressBar(); gl.addWidget(self.util, 2, 1, 1, 3)
        b6, self.v_temp = _stat("Temperature"); b7, self.v_power = _stat("Power"); b8, self.v_idle = _stat("Idle for")
        gl.addWidget(b6, 3, 1); gl.addWidget(b7, 3, 2); gl.addWidget(b8, 3, 3)
        root.addWidget(g)

        h = QGroupBox("Recent jobs"); hl = QVBoxLayout(h)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Job", "Result", "Took", "Finished", "Details"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        hh = self.table.horizontalHeader()
        for i in range(4):
            hh.setSectionResizeMode(i, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(4, QHeaderView.Stretch)
        hl.addWidget(self.table)
        root.addWidget(h, 1)

        self.footer = QLabel(""); self.footer.setStyleSheet("color:#6e7681; font-size:8.5pt")
        root.addWidget(self.footer)

    # -- rendering a snapshot (pure UI, also used by the screenshot / UI tests)
    def apply(self, snap, settings=None):
        if settings:
            self.comfy_url = settings["comfy_url"]
        level = "offline"
        if not snap.online:
            self.state.setText("ComfyUI not running")
            self.sub.setText("Nothing answers at %s (%s). RenderWatch keeps checking." % (self.comfy_url, snap.error or "offline"))
        elif snap.running:
            level = "busy"
            self.state.setText("Rendering job #%s" % snap.running[0]["number"])
            self.sub.setText("%d waiting after this one" % len(snap.pending))
        elif snap.pending:
            level = "busy"
            self.state.setText("Starting next job")
            self.sub.setText("%d waiting" % len(snap.pending))
        else:
            level = "idle"
            self.state.setText("ComfyUI idle")
            extra = ""
            if snap.autostop_in is not None:
                extra = " · auto-stop in %s" % fmt_secs(snap.autostop_in)
            self.sub.setText("Queue is empty%s" % extra)
        if snap.conflict or (snap.history and snap.history[0]["status"] == "error" and snap.online and not snap.busy):
            level = "warn" if snap.conflict else "error" if level == "idle" else level
        self.dot.setStyleSheet("font-size:20pt; color:%s; background:transparent" % COLORS[level])
        self.btn_stop.setEnabled(snap.online)
        self.btn_open.setEnabled(snap.online)

        if snap.conflict:
            who = "the LM Studio server (port %d)" % (settings or core.DEFAULTS)["lmstudio_port"] if snap.lmstudio_server \
                else "LM Studio (%s)" % ", ".join(snap.lms_app_procs)
            self.banner.setText("⚠  ComfyUI and %s are running at the same time. Stop one of them: running both can run "
                                "the GPU out of memory." % who)
            self.banner.show()
        else:
            self.banner.hide()

        on = snap.online
        self.v_running.setText(str(len(snap.running)) if on else "-")
        self.v_pending.setText(str(len(snap.pending)) if on else "-")
        self.v_elapsed.setText(fmt_secs(snap.running_elapsed) if snap.running else "-")
        self.v_avg.setText(fmt_secs(snap.avg_job_seconds))
        self.v_eta.setText(fmt_secs(snap.eta_seconds) if snap.busy and snap.eta_seconds is not None else "-")
        if on and snap.batch_total and snap.busy:
            self.batch_bar.setRange(0, snap.batch_total); self.batch_bar.setValue(snap.batch_done)
            self.batch_bar.setFormat("Batch: %d of %d done%s" % (snap.batch_done, snap.batch_total,
                                     (" · %d failed" % snap.batch_failed) if snap.batch_failed else ""))
        else:
            self.batch_bar.setRange(0, 1); self.batch_bar.setValue(0)
            self.batch_bar.setFormat("No batch running" if on else "ComfyUI not running")

        gpu = snap.gpu
        if gpu:
            self.gpu_name.setText("%s  ·  via %s" % (gpu.get("name") or "NVIDIA GPU", gpu.get("source", "")))
            tot, used = gpu["vram_total_mb"] or 1, gpu["vram_used_mb"] or 0
            self.vram.setRange(0, int(tot)); self.vram.setValue(int(min(used, tot)))
            self.vram.setFormat("%.1f / %.1f GB (%d%%)" % (used / 1024, tot / 1024, round(100 * used / tot)))
            u = gpu.get("util_pct")
            self.util.setRange(0, 100); self.util.setValue(int(u or 0)); self.util.setFormat("%d%%" % u if u is not None else "-")
            t = gpu.get("temp_c")
            self.v_temp.setText("%d °C" % t if t is not None else "-")
            hot = t is not None and t >= (settings or core.DEFAULTS)["temp_alert_c"]
            self.v_temp.setStyleSheet("color:%s" % ("#ff7b72" if hot else "#e6edf3"))
            pw, pl = gpu.get("power_w"), gpu.get("power_limit_w")
            self.v_power.setText(("%.0f W" % pw + (" / %.0f" % pl if pl else "")) if pw is not None else "-")
        else:
            self.gpu_name.setText("No NVIDIA GPU data (NVML / nvidia-smi not available)")
            for bar in (self.vram, self.util):
                bar.setRange(0, 1); bar.setValue(0); bar.setFormat("-")
            self.v_temp.setText("-"); self.v_power.setText("-")
        self.v_idle.setText(fmt_secs(snap.idle_seconds) if on and snap.idle_seconds is not None else "-")

        rows = snap.history[:50]
        self.table.setRowCount(len(rows))
        for r, j in enumerate(rows):
            res = {"success": "✓ done", "error": "✗ failed", "interrupted": "■ stopped"}.get(j["status"], j["status"])
            fin = time.strftime("%I:%M:%S %p", time.localtime(j["end"])).lstrip("0") if j["end"] else "-"
            det = j["error"] or ("%d file%s" % (j["files"], "" if j["files"] == 1 else "s"))
            vals = ["#%s" % j["number"], res, fmt_secs(j["seconds"]), fin, det]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if c == 1:
                    it.setForeground(QColor({"success": "#3fb950", "error": "#ff7b72"}.get(j["status"], "#d29922")))
                if c == 4 and j["error"]:
                    it.setToolTip(j["error"])
                self.table.setItem(r, c, it)

        parts = []
        sysd = snap.system or {}
        if on and sysd.get("comfy_version"):
            parts.append("ComfyUI %s" % sysd["comfy_version"])
        if on and sysd.get("pytorch"):
            parts.append("PyTorch %s" % sysd["pytorch"])
        if snap.lms_daemon_only:
            parts.append("lms.exe running (no LM Studio server)")
        parts.append("updated %s" % time.strftime("%I:%M:%S %p", time.localtime(snap.at)).lstrip("0"))
        parts.append("RenderWatch %s" % core.VERSION)
        self.footer.setText("  ·  ".join(parts))
        return level

    def closeEvent(self, e):
        if self.close_to_tray and self.tray_ok:
            e.ignore(); self.hide()
        else:
            e.accept(); self.quit_requested.emit()


# ----------------------------------------------------------------------------------------------- controller
class Controller(QObject):
    settings_changed = Signal(object)
    do_stop = Signal()

    def __init__(self, app, background=False):
        super().__init__()
        self.app = app
        self.settings = core.load_settings()
        self.window = MainWindow()
        self.window.setWindowIcon(make_icon(COLORS["idle"]))
        self.window.close_to_tray = self.settings["close_to_tray"]
        self.window.comfy_url = self.settings["comfy_url"]
        self.icons = {k: make_icon(c) for k, c in COLORS.items()}
        self.last_snap = None
        self.autostop_box = None

        self.tray = QSystemTrayIcon(self.icons["offline"])
        self.window.tray_ok = QSystemTrayIcon.isSystemTrayAvailable()
        menu = QMenu()
        menu.addAction("Open RenderWatch", self.show_window)
        menu.addAction("Open ComfyUI in browser", lambda: webbrowser.open(self.settings["comfy_url"]))
        menu.addSeparator()
        menu.addAction("Settings…", self.edit_settings)
        menu.addAction("Stop ComfyUI…", self.confirm_stop)
        menu.addSeparator()
        menu.addAction("Quit RenderWatch", self.quit)
        self.menu = menu
        self.tray.setContextMenu(menu)
        self.tray.setToolTip("RenderWatch: starting")
        self.tray.activated.connect(self._tray_click)
        self.tray.show()

        self.window.open_settings.connect(self.edit_settings)
        self.window.request_stop.connect(self.confirm_stop)
        self.window.quit_requested.connect(self.quit)

        self.thread = QThread()
        self.poller = Poller(self.settings)
        self.poller.moveToThread(self.thread)
        self.thread.started.connect(self.poller.start)
        self.poller.snapshot.connect(self.on_snapshot)
        self.poller.stopped.connect(self.on_stopped)
        self.settings_changed.connect(self.poller.apply_settings)
        self.do_stop.connect(self.poller.stop_comfy)
        self.thread.start(QThread.LowPriority)

        if not background or not self.window.tray_ok:
            self.show_window()

    def _tray_click(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.show_window()

    def show_window(self):
        self.window.show()
        self.window.setWindowState((self.window.windowState() & ~Qt.WindowMinimized) | Qt.WindowActive)
        self.window.raise_()
        self.window.activateWindow()

    def notify(self, title, text, level="info"):
        icon = {"info": QSystemTrayIcon.Information, "warning": QSystemTrayIcon.Warning,
                "error": QSystemTrayIcon.Critical}.get(level, QSystemTrayIcon.Information)
        log.info("alert: %s | %s", title, text)
        if self.tray.isVisible() and QSystemTrayIcon.supportsMessages():
            self.tray.showMessage(title, text, icon, 8000)

    @Slot(object, object)
    def on_snapshot(self, snap, events):
        self.last_snap = snap
        level = self.window.apply(snap, self.settings)
        self.tray.setIcon(self.icons[level])
        if not snap.online:
            tip = "RenderWatch: ComfyUI not running"
        elif snap.busy:
            tip = "RenderWatch: rendering, %d waiting" % len(snap.pending)
            if snap.batch_total:
                tip += " (%d/%d done)" % (snap.batch_done, snap.batch_total)
        else:
            tip = "RenderWatch: ComfyUI idle"
        if snap.gpu and snap.gpu.get("temp_c") is not None:
            tip += " · GPU %d °C" % snap.gpu["temp_c"]
        self.tray.setToolTip(tip[:120])
        for ev in events:
            if ev.kind == "autostop_due":
                self.autostop_prompt()
            elif ev.kind in ("comfy_online",):
                continue
            elif ev.kind == "comfy_offline":
                log.info("ComfyUI went offline")
            else:
                self.notify(ev.title, ev.text, ev.level)

    def autostop_prompt(self):
        if self.autostop_box is not None or not self.settings["autostop_enabled"]:
            return
        box = QMessageBox(QMessageBox.Warning, "RenderWatch auto-stop",
                          "ComfyUI has been idle for %d minutes and will be stopped in 30 seconds." % self.settings["autostop_minutes"],
                          QMessageBox.Cancel)
        stop_now = box.addButton("Stop now", QMessageBox.AcceptRole)
        box.setWindowIcon(self.window.windowIcon())
        left = [30]
        timer = QTimer(box)

        def tick():
            left[0] -= 1
            box.setText("ComfyUI has been idle for %d minutes and will be stopped in %d seconds." %
                        (self.settings["autostop_minutes"], left[0]))
            if left[0] <= 0:
                timer.stop(); box.done(1000)
        timer.timeout.connect(tick); timer.start(1000)
        self.autostop_box = box
        self.notify("Auto-stop ComfyUI", "ComfyUI will be stopped in 30 seconds. Open RenderWatch to cancel.", "warning")
        r = box.exec()
        timer.stop()
        self.autostop_box = None
        clicked = box.clickedButton()
        if r == 1000 or clicked is stop_now:
            # still idle? never stop a ComfyUI that got new work while the box was open
            if self.last_snap and self.last_snap.online and not self.last_snap.busy:
                self.do_stop.emit()
        else:
            self.poller.monitor.reset_idle(time.time())

    def confirm_stop(self):
        if not core.is_local_url(self.settings["comfy_url"]):
            QMessageBox.information(self.window, "RenderWatch", "ComfyUI is not on this PC; RenderWatch can only stop a local ComfyUI.")
            return
        busy = self.last_snap is not None and self.last_snap.busy
        msg = "Stop ComfyUI now?" + ("\n\nIt is RENDERING right now; the current job and the queue will be lost." if busy else "")
        if QMessageBox.question(self.window if self.window.isVisible() else None, "Stop ComfyUI", msg,
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            self.do_stop.emit()

    @Slot(bool, str)
    def on_stopped(self, ok, msg):
        self.notify("ComfyUI stopped" if ok else "Could not stop ComfyUI", msg, "info" if ok else "error")

    def edit_settings(self):
        d = SettingsDialog(self.settings, self.window if self.window.isVisible() else None)
        if d.exec() == QDialog.Accepted:
            self.settings = core.save_settings(d.s)
            self.window.close_to_tray = self.settings["close_to_tray"]
            self.window.comfy_url = self.settings["comfy_url"]
            self.settings_changed.emit(dict(self.settings))

    def quit(self):
        self.tray.hide()
        QTimer.singleShot(0, self.app.quit)

    def shutdown(self):
        """Stop the poll timer inside its own thread, let Qt delete the poller there, then end the thread."""
        if self.thread.isRunning():
            QMetaObject.invokeMethod(self.poller, "stop", Qt.BlockingQueuedConnection)
            self.thread.finished.connect(self.poller.deleteLater)
            self.thread.quit()
            self.thread.wait(5000)
        self.tray.hide()
        self.window.close_to_tray = False
        self.window.hide()
        self.window.deleteLater()
        self.menu.deleteLater()


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--version" in argv:
        print(core.VERSION); return 0
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")
    os.makedirs(core.data_dir(), exist_ok=True)
    logging.basicConfig(filename=os.path.join(core.data_dir(), "renderwatch.log"), level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    if os.name == "nt":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("CoreyBlackwell.RenderWatch")
        except (AttributeError, OSError):
            pass
    app = QApplication(sys.argv[:1])
    app.setApplicationName("RenderWatch")
    app.setQuitOnLastWindowClosed(False)
    inst = SingleInstance()
    if not inst.acquire():
        inst.notify_running()
        log.info("already running: asked the running copy to show its window")
        return 0
    ctl = Controller(app, background="--background" in argv or "--minimized" in argv)
    inst.listen(ctl.show_window)
    log.info("RenderWatch %s started", core.VERSION)
    code = app.exec()
    ctl.shutdown()
    QApplication.sendPostedEvents(None, 0)      # run the deleteLater()s while QApplication still exists
    del ctl, inst
    log.info("RenderWatch exit")
    return code


if __name__ == "__main__":
    sys.exit(main())
