"""Render the RenderWatch window with DEMO data (no real PC involved) to screenshot.png. Also writes renderwatch.ico.
Run on any machine: QT_QPA_PLATFORM=offscreen python tests/make_screenshot.py"""
import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["RENDERWATCH_DATA"] = tempfile.mkdtemp(prefix="rw-shot-")
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT); sys.path.insert(0, HERE)
from PySide6.QtWidgets import QApplication  # noqa: E402
from PySide6.QtGui import QFont  # noqa: E402
import app as rw  # noqa: E402
import core  # noqa: E402
from fixtures import hist_entry, qitem, system_stats  # noqa: E402

qa = QApplication([])
for fam in ("Segoe UI", "DejaVu Sans", "Noto Sans"):
    qa.setFont(QFont(fam, 10))
    break
now = 1_764_441_000.0
base = int((now - 3600) * 1000)
hist = {}
demo = [(31, 74, "success", 1), (32, 71, "success", 1), (33, 12, "error", 0), (34, 77, "success", 1), (35, 69, "success", 1),
        (36, 73, "success", 1), (37, 70, "success", 1)]
t = base
for n, secs, st, files in demo:
    pid = "demo-%d" % n
    hist[pid] = hist_entry(n, pid, t, secs, st, files, ("WanImageToVideo", "Allocation on device: CUDA out of memory") if st == "error" else None)
    t += int(secs * 1000) + 2000
m = core.Monitor(core.DEFAULTS)
raw = {"queue": {"queue_running": [], "queue_pending": []}, "history": dict(hist), "system": system_stats()}
m.update(now - 400, True, raw)
raw["queue"] = {"queue_running": [qitem(38, "demo-38")], "queue_pending": [qitem(n, "demo-%d" % n) for n in range(39, 45)]}
m.update(now - 330, True, raw)
m.batch_ids |= {"demo-36", "demo-37"}     # two jobs of this batch already done
gpu = {"name": "NVIDIA GeForce RTX 3070", "vram_used_mb": 7190, "vram_total_mb": 8192, "temp_c": 71, "util_pct": 98,
       "power_w": 214.0, "power_limit_w": 220.0, "source": "NVML"}
snap, _ = m.update(now - 290, True, raw, gpu=gpu)
w = rw.MainWindow()
w.setWindowIcon(rw.make_icon(rw.COLORS["busy"]))
w.apply(snap, core.DEFAULTS)
w.resize(780, 720)
w.show()
qa.processEvents()
out = os.path.join(ROOT, "screenshot.png")
w.grab().save(out)
print("wrote", out)

# app icon (multi-size .ico) from the same painter used for the tray
pngs = []
for size in (16, 24, 32, 48, 64, 128, 256):
    p = os.path.join(os.environ["RENDERWATCH_DATA"], "i%d.png" % size)
    rw.make_icon(rw.COLORS["busy"], size).pixmap(size, size).save(p)
    pngs.append(p)
try:
    from PIL import Image
    big = Image.open(pngs[-1])
    big.save(os.path.join(ROOT, "renderwatch.ico"), sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])
    print("wrote renderwatch.ico")
except ImportError:
    print("Pillow missing: icon not written")
