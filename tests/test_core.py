"""Engine tests (no Qt). Run: python -m unittest discover -s tests -v   (from the renderwatch folder)."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import core  # noqa: E402
from fixtures import FakeComfy, T0, hist_entry, qitem, system_stats  # noqa: E402


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


class Settings(unittest.TestCase):
    def test_defaults_and_roundtrip(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "sub", "settings.json")
        self.assertEqual(core.load_settings(p), core.DEFAULTS)
        self.assertFalse(core.DEFAULTS["autostop_enabled"], "auto-stop must be off by default")
        s = dict(core.DEFAULTS, comfy_url="127.0.0.1:8189/", autostop_minutes=30, notify_failed=False)
        saved = core.save_settings(s, p)
        self.assertEqual(saved["comfy_url"], "http://127.0.0.1:8189")
        self.assertEqual(core.load_settings(p), saved)

    def test_garbage(self):
        d = tempfile.mkdtemp(); p = os.path.join(d, "settings.json")
        open(p, "w").write("{not json")
        self.assertEqual(core.load_settings(p), core.DEFAULTS)
        open(p, "w").write(json.dumps([1, 2]))
        self.assertEqual(core.load_settings(p), core.DEFAULTS)
        c = core.clean_settings({"poll_seconds": 0.01, "autostop_minutes": -5, "temp_alert_c": "hot", "comfy_url": "ftp://x",
                                 "notify_failed": "yes", "autostop_enabled": 1, "unknown": 5})
        self.assertEqual(c["poll_seconds"], 1.0)
        self.assertEqual(c["autostop_minutes"], 1)
        self.assertEqual(c["temp_alert_c"], 85)
        self.assertEqual(c["comfy_url"], core.DEFAULTS["comfy_url"])
        self.assertIs(c["notify_failed"], True)
        self.assertIs(c["autostop_enabled"], False, "only a real boolean turns auto-stop on")
        self.assertNotIn("unknown", c)

    def test_data_dir(self):
        os.environ["RENDERWATCH_DATA"] = "/tmp/rwx"
        try:
            self.assertEqual(core.data_dir(), "/tmp/rwx")
        finally:
            del os.environ["RENDERWATCH_DATA"]
        os.environ["APPDATA"] = r"C:\Users\demo\AppData\Roaming"
        try:
            self.assertTrue(core.data_dir().endswith("RenderWatch"))
        finally:
            del os.environ["APPDATA"]

    def test_urls(self):
        n = core.normalize_url
        self.assertEqual(n("http://127.0.0.1:8188/"), "http://127.0.0.1:8188")
        self.assertEqual(n(" localhost:8188 "), "http://localhost:8188")
        self.assertEqual(n("https://box.lan/comfy/"), "https://box.lan/comfy")
        for bad in ("", "   ", "file:///c:/x", "javascript:alert(1)", "http://", "http://h:99999"):
            with self.assertRaises(ValueError, msg=bad):
                n(bad)
        self.assertTrue(core.is_local_url("http://127.0.0.1:8188"))
        self.assertTrue(core.is_local_url("http://localhost:8188"))
        self.assertFalse(core.is_local_url("http://192.168.1.20:8188"))


class Parsing(unittest.TestCase):
    def test_queue(self):
        r, p = core.parse_queue({"queue_running": [qitem(5, "a")], "queue_pending": [qitem(8, "c"), qitem(7, "b"), "junk", [1]]})
        self.assertEqual([x["id"] for x in r], ["a"])
        self.assertEqual([x["number"] for x in p], [7, 8])
        self.assertEqual(r[0]["nodes"], 12)
        self.assertEqual(core.parse_queue(None), ([], []))
        self.assertEqual(core.parse_queue({"queue_running": None}), ([], []))

    def test_history(self):
        h = {"a": hist_entry(1, "a", T0, 30.5, files=2),
             "b": hist_entry(2, "b", T0 + 40000, 12, "error", error=("KSampler", "CUDA out of memory. Tried to allocate 2.00 GiB\n")),
             "c": hist_entry(3, "c", T0 + 60000, 3, "interrupted"),
             "bad": "x", "bad2": {"status": 5, "prompt": "x"}}
        j = core.parse_history(h)
        ids = [x["id"] for x in j]
        self.assertEqual(ids[:3], ["c", "b", "a"], "newest first")
        a = next(x for x in j if x["id"] == "a")
        self.assertAlmostEqual(a["seconds"], 30.5, places=2)
        self.assertEqual(a["files"], 2)
        self.assertEqual(a["status"], "success")
        b = next(x for x in j if x["id"] == "b")
        self.assertEqual(b["status"], "error")
        self.assertEqual(b["error"], "KSampler: CUDA out of memory. Tried to allocate 2.00 GiB")
        c = next(x for x in j if x["id"] == "c")
        self.assertEqual(c["error"], "interrupted")
        self.assertEqual(core.parse_history(None), [])
        self.assertEqual(core.parse_history([]), [])

    def test_system(self):
        s = core.parse_system(system_stats())
        self.assertEqual(s["comfy_version"], "0.3.68")
        self.assertEqual(s["python"], "3.12.10")
        self.assertIn("3070", s["device"])
        self.assertEqual(core.parse_system("x"), {})

    def test_smi(self):
        g = core.parse_smi("NVIDIA GeForce RTX 4090, 18734, 24564, 71, 98, 412.35, 450.00\n")
        self.assertEqual(g["name"], "NVIDIA GeForce RTX 4090")
        self.assertEqual((g["vram_used_mb"], g["vram_total_mb"], g["temp_c"], g["util_pct"]), (18734, 24564, 71, 98))
        self.assertAlmostEqual(g["power_w"], 412.35)
        g = core.parse_smi("Quadro P400, 100, 2048, 40, 0, [N/A], [N/A]")
        self.assertIsNone(g["power_w"])
        for bad in ("", "garbage", "a, b, c, d, e, f, g", None):
            self.assertIsNone(core.parse_smi(bad))

    def test_gpu_reader_fallback_and_giveup(self):
        calls = []
        r = core.GpuReader(smi_runner=lambda: calls.append(1) or "RTX, 1, 2, 3, 4, 5, 6", use_nvml=False)
        self.assertEqual(r.read()["source"], "nvidia-smi")

        def boom():
            calls.append(1); raise FileNotFoundError("nvidia-smi")
        r = core.GpuReader(smi_runner=boom, use_nvml=False)
        calls.clear()
        for _ in range(10):
            self.assertIsNone(r.read())
        self.assertEqual(len(calls), 3, "no NVIDIA GPU: stop spawning nvidia-smi after 3 failures")

    def test_fmt(self):
        self.assertEqual(core.fmt_secs(None), "-")
        self.assertEqual(core.fmt_secs(5.4), "5s")
        self.assertEqual(core.fmt_secs(125), "2m 05s")
        self.assertEqual(core.fmt_secs(3 * 3600 + 7 * 60), "3h 07m")


class Client(unittest.TestCase):
    def test_offline(self):
        port = free_port()
        t = time.time()
        online, raw, err = core.ComfyClient("http://127.0.0.1:%d" % port, timeout=1).poll()
        self.assertFalse(online)
        self.assertEqual(raw, {})
        # Linux refuses at once; Windows retries a refused loopback connect for ~2 s, so it can time out instead
        self.assertTrue("refused" in err or "timed out" in err, err)
        self.assertLess(time.time() - t, 3)

    def test_not_comfy(self):
        # something else on the port answering non-JSON / 404 is "not running", not a crash
        from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
        import threading
        srv = ThreadingHTTPServer(("127.0.0.1", 0), SimpleHTTPRequestHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            online, raw, err = core.ComfyClient("http://127.0.0.1:%d" % srv.server_address[1]).poll()
            self.assertFalse(online)
            self.assertTrue(err)
        finally:
            srv.shutdown(); srv.server_close()

    def test_online(self):
        f = FakeComfy()
        try:
            f.queue = {"queue_running": [qitem(4, "r")], "queue_pending": [qitem(5, "p")]}
            f.history = {"a": hist_entry(1, "a", T0, 10)}
            online, raw, err = core.ComfyClient(f.url).poll(history_items=7)
            self.assertTrue(online)
            self.assertEqual(err, "")
            self.assertIn("/history?max_items=7", f.hits)
            self.assertEqual(len(raw["queue"]["queue_running"]), 1)
            self.assertIn("a", raw["history"])
            f.system = None  # /system_stats returning null must not break the poll
            online, raw, _ = core.ComfyClient(f.url).poll()
            self.assertTrue(online)
        finally:
            f.close()


def q(running=(), pending=()):
    return {"queue_running": [qitem(n, i) for n, i in running], "queue_pending": [qitem(n, i) for n, i in pending]}


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.m = core.Monitor(core.DEFAULTS)
        self.hist = {"old": hist_entry(1, "old", T0, 20)}

    def up(self, now, queue, **kw):
        return self.m.update(now, True, {"queue": queue, "history": dict(self.hist), "system": system_stats()}, **kw)

    def kinds(self, events):
        return [e.kind for e in events]

    def test_old_history_never_alerts(self):
        self.hist["oldfail"] = hist_entry(0, "oldfail", T0 - 99999, 5, "error", error=("X", "boom"))
        snap, ev = self.up(100, q())
        self.assertEqual(ev, [])
        self.assertFalse(snap.busy)

    def test_batch_progress_and_done(self):
        self.up(100, q())
        snap, ev = self.up(102, q([(2, "j2")], [(3, "j3"), (4, "j4")]))
        self.assertEqual((snap.batch_total, snap.batch_done), (3, 0))
        self.assertEqual(snap.running_elapsed, 0)
        self.assertEqual(snap.avg_job_seconds, 20)
        self.assertEqual(snap.eta_seconds, 20 + 40)
        self.hist["j2"] = hist_entry(2, "j2", T0 + 1000, 10)
        snap, ev = self.up(112, q([(3, "j3")], [(4, "j4")]))
        self.assertEqual((snap.batch_total, snap.batch_done), (3, 1))
        self.assertEqual(ev, [])
        snap, ev = self.up(115, q([(3, "j3")], [(4, "j4"), (5, "j5")]))   # more work added mid-batch
        self.assertEqual((snap.batch_total, snap.batch_done), (4, 1))
        self.assertEqual(snap.running_elapsed, 3)
        self.hist["j3"] = hist_entry(3, "j3", T0 + 2000, 10)
        self.hist["j4"] = hist_entry(4, "j4", T0 + 3000, 10)
        self.hist["j5"] = hist_entry(5, "j5", T0 + 4000, 10)
        snap, ev = self.up(150, q())
        self.assertEqual(self.kinds(ev), ["batch_done"])
        self.assertIn("4 jobs finished in 48s", ev[0].text)
        self.assertEqual(ev[0].level, "info")
        snap, ev = self.up(152, q())
        self.assertEqual(ev, [], "batch alert fires once")

    def test_failure_alert_and_batch_with_failures(self):
        self.up(100, q())
        self.up(101, q([(2, "j2")], [(3, "j3")]))
        self.hist["j2"] = hist_entry(2, "j2", T0, 4, "error", error=("VAEDecode", "Allocation on device"))
        snap, ev = self.up(105, q([(3, "j3")]))
        self.assertEqual(self.kinds(ev), ["job_failed"])
        self.assertEqual(ev[0].level, "error")
        self.assertIn("VAEDecode: Allocation on device", ev[0].text)
        self.assertEqual(snap.batch_failed, 1)
        self.hist["j3"] = hist_entry(3, "j3", T0 + 5000, 4)
        snap, ev = self.up(110, q())
        self.assertEqual(self.kinds(ev), ["batch_done"])
        self.assertIn("1 failed", ev[0].text)
        self.assertEqual(ev[0].level, "warning")

    def test_job_between_polls(self):
        self.up(100, q())
        self.hist["fast"] = hist_entry(2, "fast", T0, 1)
        snap, ev = self.up(103, q())
        self.assertEqual(self.kinds(ev), ["batch_done"])
        self.hist["fastfail"] = hist_entry(3, "fastfail", T0, 1, "error", error=("X", "bad"))
        snap, ev = self.up(106, q())
        self.assertEqual(self.kinds(ev), ["job_failed"])

    def test_alert_switches(self):
        self.m.set_settings(dict(core.DEFAULTS, notify_batch_done=False, notify_failed=False))
        self.up(100, q())
        self.up(101, q([(2, "j2")]))
        self.hist["j2"] = hist_entry(2, "j2", T0, 4, "error", error=("X", "y"))
        snap, ev = self.up(105, q())
        self.assertEqual(ev, [])

    def test_offline_and_back(self):
        snap, ev = self.m.update(100, False, {}, "connection refused")
        self.assertFalse(snap.online)
        self.assertEqual(ev, [])
        snap, ev = self.up(103, q())
        self.assertEqual(self.kinds(ev), ["comfy_online"])
        self.up(104, q([(2, "j2")]))
        snap, ev = self.m.update(106, False, {}, "connection refused")
        self.assertEqual(self.kinds(ev), ["comfy_offline"])
        self.assertIsNone(snap.idle_seconds)
        # restart: history from before must not re-alert, and the batch that died does not count as "finished"
        self.hist["j2"] = hist_entry(2, "j2", T0, 4, "error", error=("X", "y"))
        snap, ev = self.up(110, q())
        self.assertEqual(self.kinds(ev), ["comfy_online"])
        self.assertEqual(snap.batch_total, 0)

    def test_history_unavailable(self):
        snap, ev = self.m.update(100, True, {"queue": q([(1, "a")]), "history": None, "system": None})
        self.assertTrue(snap.online)
        self.assertEqual(snap.history, [])
        self.assertEqual(snap.system, {})

    def test_autostop(self):
        self.m.set_settings(dict(core.DEFAULTS, autostop_enabled=True, autostop_minutes=10))
        snap, ev = self.up(1000, q())
        self.assertEqual(snap.autostop_in, 600)
        snap, ev = self.up(1500, q([(2, "j2")]))     # busy resets idle
        self.assertIsNone(snap.autostop_in)
        self.hist["j2"] = hist_entry(2, "j2", T0, 4)
        self.up(1510, q())
        snap, ev = self.up(2000, q())
        self.assertEqual(snap.autostop_in, 110)
        self.assertNotIn("autostop_due", self.kinds(ev))
        snap, ev = self.up(2110, q())
        self.assertEqual(self.kinds(ev), ["autostop_due"])
        snap, ev = self.up(2200, q())
        self.assertEqual(ev, [], "fires once")
        self.m.reset_idle(2200)          # user pressed Cancel
        snap, ev = self.up(2201, q())
        self.assertEqual(snap.autostop_in, 599)

    def test_autostop_off_by_default(self):
        self.up(0, q())
        snap, ev = self.up(10 ** 6, q())
        self.assertIsNone(snap.autostop_in)
        self.assertEqual(ev, [])

    def test_lmstudio(self):
        snap, ev = self.up(100, q(), lms_server=True)
        self.assertTrue(snap.conflict)
        self.assertEqual(self.kinds(ev), ["lmstudio"])
        self.assertIn("1235", ev[0].text)
        snap, ev = self.up(103, q(), lms_server=True)
        self.assertEqual(ev, [], "warn once per overlap")
        snap, ev = self.up(106, q())
        self.assertFalse(snap.conflict)
        snap, ev = self.up(109, q(), lms_procs=["lm studio.exe", "lms.exe"])
        self.assertEqual(self.kinds(ev), ["lmstudio"])
        self.assertIn("lm studio.exe", ev[0].text)
        self.assertNotIn("lms.exe", ev[0].text)
        self.up(110, q())
        # the bare lms.exe daemon (no server, no app) is only a note, not an alert
        snap, ev = self.up(111, q(), lms_procs=["lms.exe"])
        self.assertEqual(ev, [])
        self.assertFalse(snap.conflict)
        self.assertTrue(snap.lms_daemon_only)
        # LM Studio alone (ComfyUI offline) is fine
        snap, ev = self.m.update(112, False, {}, "", lms_server=True)
        self.assertFalse(snap.conflict)

    def test_temp(self):
        g = {"name": "x", "vram_used_mb": 1, "vram_total_mb": 2, "temp_c": 86}
        snap, ev = self.up(100, q(), gpu=g)
        self.assertEqual(self.kinds(ev), ["temp"])
        snap, ev = self.up(103, q(), gpu=dict(g, temp_c=84))
        self.assertEqual(ev, [], "no flapping just under the limit")
        self.up(106, q(), gpu=dict(g, temp_c=79))
        snap, ev = self.up(109, q(), gpu=dict(g, temp_c=90))
        self.assertEqual(self.kinds(ev), ["temp"])


class Stopping(unittest.TestCase):
    def test_looks_like_comfy(self):
        y = core.looks_like_comfy
        self.assertTrue(y("python.exe", ["C:\\ComfyUI_windows_portable\\python_embeded\\python.exe", "-s", "ComfyUI\\main.py", "--windows-standalone-build"]))
        self.assertTrue(y("python.exe", ["python", "main.py", "--listen"]))
        self.assertTrue(y("ComfyUI.exe", []))
        self.assertFalse(y("python.exe", ["python", "-m", "http.server", "8188"]))
        self.assertFalse(y("LM Studio.exe", []))
        self.assertFalse(y("msedge.exe", ["msedge", "comfy"]))
        self.assertFalse(y("python.exe", ["python", "domain.py"]))

    def test_remote_refused(self):
        ok, msg = core.stop_comfy("http://192.168.1.50:8188")
        self.assertFalse(ok)
        self.assertIn("not on this PC", msg)

    def test_nothing_listening(self):
        ok, msg = core.stop_comfy("http://127.0.0.1:%d" % free_port())
        self.assertFalse(ok)
        self.assertIn("No process", msg)

    def _spawn(self, script_dir, script, port):
        p = subprocess.Popen([sys.executable, os.path.join(script_dir, script), str(port)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            if core.port_open(port):
                return p
            time.sleep(0.05)
        p.kill(); self.fail("child did not listen")

    def test_other_program_not_stopped(self):
        d = tempfile.mkdtemp()
        open(os.path.join(d, "otherapp.py"), "w").write(
            "import sys,socket,time\ns=socket.socket();s.bind(('127.0.0.1',int(sys.argv[1])));s.listen();time.sleep(60)\n")
        port = free_port()
        p = self._spawn(d, "otherapp.py", port)
        try:
            ok, msg = core.stop_comfy("http://127.0.0.1:%d" % port)
            self.assertFalse(ok, msg)
            self.assertIn("does not look like ComfyUI", msg)
            self.assertIsNone(p.poll(), "other program is still running")
        finally:
            p.kill(); p.wait()

    def test_fake_comfy_stopped(self):
        d = os.path.join(tempfile.mkdtemp(), "ComfyUI")
        os.makedirs(d)
        open(os.path.join(d, "main.py"), "w").write(
            "import sys,socket,time\ns=socket.socket();s.bind(('127.0.0.1',int(sys.argv[1])));s.listen();time.sleep(60)\n")
        port = free_port()
        p = self._spawn(d, "main.py", port)
        try:
            ok, msg = core.stop_comfy("http://127.0.0.1:%d" % port, grace=5)
            self.assertTrue(ok, msg)
            p.wait(timeout=10)
            self.assertFalse(core.port_open(port))
        finally:
            if p.poll() is None:
                p.kill()


class LmStudio(unittest.TestCase):
    def test_port_probe(self):
        s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen(); port = s.getsockname()[1]
        try:
            self.assertTrue(core.port_open(port))
        finally:
            s.close()
        self.assertFalse(core.port_open(free_port()))

    def test_process_scan_runs(self):
        self.assertIsInstance(core.lmstudio_processes(), list)


if __name__ == "__main__":
    unittest.main()
