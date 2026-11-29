"""Windows-only checks against the real PC (read-only: never starts or stops ComfyUI or LM Studio).
Run from the renderwatch folder: python tests\\test_windows.py"""
import ctypes
import os
import subprocess
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import core  # noqa: E402


@unittest.skipUnless(os.name == "nt", "Windows only")
class RealPC(unittest.TestCase):
    def test_nvml_matches_smi(self):
        r = core.GpuReader()
        g = r.read()
        if g is None:
            self.skipTest("no NVIDIA GPU")
        self.assertEqual(g["source"], "NVML", "NVML should load from the driver's nvml.dll")
        smi = core.parse_smi(core._run_smi())
        self.assertIsNotNone(smi, "nvidia-smi output parsed")
        self.assertAlmostEqual(g["vram_total_mb"], smi["vram_total_mb"], delta=64)
        self.assertLess(abs(g["vram_used_mb"] - smi["vram_used_mb"]), 1024)
        self.assertLess(abs(g["temp_c"] - smi["temp_c"]), 6)
        self.assertEqual(g["name"], smi["name"])
        print("\n  GPU: %s, VRAM %.0f/%.0f MB, %s C, %s%%, %s W" % (g["name"], g["vram_used_mb"], g["vram_total_mb"],
                                                               g["temp_c"], g["util_pct"], g["power_w"]))
        t = time.perf_counter()
        for _ in range(50):
            r.read()
        per = (time.perf_counter() - t) / 50
        self.assertLess(per, 0.05, "an NVML poll is cheap")
        print("  NVML read: %.2f ms" % (per * 1000))

    def test_mutex_second_process_sees_it(self):
        sys.path.insert(0, os.path.dirname(HERE))
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.restype = ctypes.c_void_p
        name = "Local\\RenderWatch-test-%d" % os.getpid()
        h = k32.CreateMutexW(None, False, name)
        self.assertEqual(ctypes.get_last_error(), 0)
        code = ("import ctypes;k=ctypes.WinDLL('kernel32',use_last_error=True);k.CreateMutexW.restype=ctypes.c_void_p;"
                "k.CreateMutexW(None,False,%r);print(ctypes.get_last_error())" % name)
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30).stdout.strip()
        self.assertEqual(out, "183", "second process gets ERROR_ALREADY_EXISTS")
        k32.CloseHandle(ctypes.c_void_p(h))

    def test_comfy_poll_real(self):
        online, raw, err = core.ComfyClient("http://127.0.0.1:8188").poll()
        snap, _ = core.Monitor(core.DEFAULTS).update(time.time(), online, raw, err)
        print("\n  ComfyUI on 8188: %s %s" % ("online" if online else "offline", err))
        if online:
            self.assertIsInstance(snap.history, list)

    def test_lmstudio_probe_real(self):
        t = time.perf_counter()
        procs = core.lmstudio_processes()
        took = time.perf_counter() - t
        print("\n  LM Studio server 1235: %s, processes: %s (scan %.0f ms)" % (core.port_open(1235), procs, took * 1000))
        self.assertLess(took, 3.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
