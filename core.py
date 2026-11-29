"""RenderWatch engine: everything that is not UI. No Qt imports here so it can be unit-tested anywhere.

- ComfyUI: GET /queue, /history?max_items=N, /system_stats (short timeouts, never raises to the caller).
- GPU: NVML through ctypes (nvml.dll ships with the NVIDIA driver), falling back to nvidia-smi.
- LM Studio: is the local server port open, is an LM Studio / lms process running.
- Monitor: turns raw polls into a Snapshot plus a list of alert Events (batch finished, queue empty,
  job failed, LM Studio running alongside ComfyUI, GPU hot, auto-stop due).
"""
import ctypes
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

APP = "RenderWatch"
VERSION = "1.0.0"

DEFAULTS = {
    "comfy_url": "http://127.0.0.1:8188",
    "poll_seconds": 2.5,
    "history_items": 25,
    "notify_batch_done": True,
    "notify_failed": True,
    "notify_lmstudio": True,
    "notify_temp": True,
    "temp_alert_c": 85,
    "lmstudio_port": 1235,
    "autostop_enabled": False,
    "autostop_minutes": 15,
    "close_to_tray": True,
}


# ----------------------------------------------------------------------------------------------- settings
def data_dir():
    override = os.environ.get("RENDERWATCH_DATA")
    if override:
        return override
    base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, APP)


def normalize_url(url):
    """Return a clean base URL (scheme://host:port, no trailing slash) or raise ValueError."""
    url = (url or "").strip()
    if not url:
        raise ValueError("ComfyUI URL is empty")
    if "://" not in url:
        url = "http://" + url
    p = urllib.parse.urlsplit(url)
    if p.scheme not in ("http", "https"):
        raise ValueError("ComfyUI URL must start with http:// or https://")
    if not p.hostname:
        raise ValueError("ComfyUI URL has no host")
    try:
        port = p.port
    except ValueError:
        raise ValueError("ComfyUI URL has a bad port")
    host = p.hostname if ":" not in p.hostname else "[%s]" % p.hostname
    path = p.path.rstrip("/")
    return "%s://%s%s%s" % (p.scheme, host, ":%d" % port if port else "", path)


def is_local_url(url):
    try:
        host = urllib.parse.urlsplit(url).hostname or ""
    except ValueError:
        return False
    return host in ("127.0.0.1", "localhost", "::1") or host.startswith("127.")


def clean_settings(raw):
    s = dict(DEFAULTS)
    if not isinstance(raw, dict):
        return s
    for k, default in DEFAULTS.items():
        if k not in raw:
            continue
        v = raw[k]
        try:
            if isinstance(default, bool):
                if isinstance(v, bool):
                    s[k] = v
            elif isinstance(default, int):
                s[k] = int(v)
            elif isinstance(default, float):
                s[k] = float(v)
            elif k == "comfy_url":
                s[k] = normalize_url(v)
            else:
                s[k] = str(v)
        except (TypeError, ValueError):
            pass
    s["poll_seconds"] = min(max(s["poll_seconds"], 1.0), 30.0)
    s["history_items"] = min(max(s["history_items"], 5), 200)
    s["temp_alert_c"] = min(max(s["temp_alert_c"], 50), 105)
    s["lmstudio_port"] = min(max(s["lmstudio_port"], 1), 65535)
    s["autostop_minutes"] = min(max(s["autostop_minutes"], 1), 24 * 60)
    return s


def load_settings(path=None):
    path = path or os.path.join(data_dir(), "settings.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            return clean_settings(json.load(f))
    except (OSError, ValueError):
        return dict(DEFAULTS)


def save_settings(settings, path=None):
    path = path or os.path.join(data_dir(), "settings.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    s = clean_settings(settings)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(s, f, indent=2, sort_keys=True)
    os.replace(tmp, path)
    return s


# ----------------------------------------------------------------------------------------------- ComfyUI API
class ComfyClient:
    def __init__(self, base_url, timeout=2.0, opener=None):
        self.base = normalize_url(base_url)
        self.timeout = timeout
        # no proxies: this talks to localhost and must not leak through a system proxy
        self._open = opener or urllib.request.build_opener(urllib.request.ProxyHandler({})).open

    def get(self, path):
        with self._open(self.base + path, timeout=self.timeout) as r:
            body = r.read(8 * 1024 * 1024 + 1)
        if len(body) > 8 * 1024 * 1024:
            raise ValueError("response too large")
        return json.loads(body.decode("utf-8", "replace"))

    def poll(self, history_items=25):
        """Return (online, raw dict, error text). Never raises."""
        raw = {}
        try:
            raw["queue"] = self.get("/queue")
        except (OSError, ValueError, urllib.error.URLError) as e:
            return False, {}, _short_err(e)
        for key, path in (("history", "/history?max_items=%d" % history_items), ("system", "/system_stats")):
            try:
                raw[key] = self.get(path)
            except (OSError, ValueError, urllib.error.URLError):
                raw[key] = None
        return True, raw, ""


def _short_err(e):
    reason = getattr(e, "reason", None)
    if isinstance(reason, BaseException):
        e = reason
    if isinstance(e, ConnectionRefusedError) or "refused" in str(e).lower() or "10061" in str(e):
        return "connection refused"
    if isinstance(e, (socket.timeout, TimeoutError)) or "timed out" in str(e).lower():
        return "timed out"
    return str(e)[:120] or e.__class__.__name__


def _queue_item(item):
    """ComfyUI queue entries are [number, prompt_id, prompt, extra_data, outputs_to_execute]."""
    if not isinstance(item, (list, tuple)) or len(item) < 2:
        return None
    graph = item[2] if len(item) > 2 and isinstance(item[2], dict) else {}
    extra = item[3] if len(item) > 3 and isinstance(item[3], dict) else {}
    ct = extra.get("create_time")
    return {"number": item[0], "id": str(item[1]), "nodes": len(graph),
            "created": ct / 1000.0 if isinstance(ct, (int, float)) and ct > 1e11 else None}


def parse_queue(q):
    q = q if isinstance(q, dict) else {}
    running = [x for x in map(_queue_item, q.get("queue_running") or []) if x]
    pending = [x for x in map(_queue_item, q.get("queue_pending") or []) if x]
    pending.sort(key=lambda x: (x["number"] if isinstance(x["number"], (int, float)) else 0))
    return running, pending


def parse_history(h):
    """Return newest-first list of finished jobs: id, number, status, start, end, seconds, outputs, error."""
    jobs = []
    if not isinstance(h, dict):
        return jobs
    for pid, entry in h.items():
        if not isinstance(entry, dict):
            continue
        status = entry.get("status") if isinstance(entry.get("status"), dict) else {}
        prompt = entry.get("prompt") if isinstance(entry.get("prompt"), (list, tuple)) else []
        number = prompt[0] if prompt else None
        start = end = None
        error = ""
        for m in status.get("messages") or []:
            if not isinstance(m, (list, tuple)) or len(m) < 2 or not isinstance(m[1], dict):
                continue
            kind, data = m[0], m[1]
            ts = data.get("timestamp")
            ts = ts / 1000.0 if isinstance(ts, (int, float)) else None
            if kind == "execution_start":
                start = ts
            elif kind in ("execution_success", "execution_error", "execution_interrupted"):
                end = ts
                if kind == "execution_error":
                    error = "%s: %s" % (data.get("node_type") or "node", (data.get("exception_message") or "error").strip())
                elif kind == "execution_interrupted":
                    error = "interrupted"
        st = status.get("status_str") or ("success" if status.get("completed") else "unknown")
        if error == "interrupted" and st == "error":
            st = "interrupted"
        outputs = entry.get("outputs") if isinstance(entry.get("outputs"), dict) else {}
        files = 0
        for o in outputs.values():
            if isinstance(o, dict):
                for v in o.values():
                    if isinstance(v, list):
                        files += sum(1 for x in v if isinstance(x, dict) and "filename" in x)
        jobs.append({"id": str(pid), "number": number, "status": st, "start": start, "end": end,
                     "seconds": (end - start) if start and end and end >= start else None,
                     "files": files, "error": error[:400]})
    jobs.sort(key=lambda j: (j["end"] or 0, j["number"] if isinstance(j["number"], (int, float)) else 0), reverse=True)
    return jobs


def parse_system(s):
    if not isinstance(s, dict):
        return {}
    sysd = s.get("system") if isinstance(s.get("system"), dict) else {}
    devs = [d for d in (s.get("devices") or []) if isinstance(d, dict)]
    out = {"comfy_version": sysd.get("comfyui_version") or "", "python": (sysd.get("python_version") or "").split(" ")[0],
           "pytorch": sysd.get("pytorch_version") or ""}
    if devs:
        d = devs[0]
        out.update({"device": d.get("name") or "", "torch_vram_total": d.get("vram_total"),
                    "torch_vram_free": d.get("vram_free")})
    return out


# ----------------------------------------------------------------------------------------------- GPU
class _NvmlMemory(ctypes.Structure):
    _fields_ = [("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong), ("used", ctypes.c_ulonglong)]


class _NvmlUtil(ctypes.Structure):
    _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]


class GpuReader:
    """Reads GPU 0. NVML first (no process per poll), nvidia-smi as a fallback. Never raises from read()."""

    def __init__(self, smi_runner=None, use_nvml=True):
        self.nvml = None
        self.handle = None
        self.source = "none"
        self._smi = smi_runner or _run_smi
        self._smi_failed = 0
        if use_nvml:
            self._init_nvml()

    def _init_nvml(self):
        names = ["nvml.dll", os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvml.dll"),
                 os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "NVIDIA Corporation", "NVSMI", "nvml.dll")] \
            if os.name == "nt" else ["libnvidia-ml.so.1"]
        for n in names:
            try:
                lib = ctypes.CDLL(n)
                if lib.nvmlInit_v2() != 0:
                    continue
                h = ctypes.c_void_p()
                if lib.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(h)) != 0:
                    continue
                self.nvml, self.handle, self.source = lib, h, "NVML"
                return
            except (OSError, AttributeError):
                continue

    def _read_nvml(self):
        lib, h = self.nvml, self.handle
        name = ctypes.create_string_buffer(96)
        mem = _NvmlMemory()
        util = _NvmlUtil()
        temp = ctypes.c_uint()
        power = ctypes.c_uint()
        limit = ctypes.c_uint()
        if lib.nvmlDeviceGetMemoryInfo(h, ctypes.byref(mem)) != 0:
            raise OSError("NVML memory read failed")
        g = {"name": "", "vram_used_mb": mem.used / 1048576.0, "vram_total_mb": mem.total / 1048576.0,
             "temp_c": None, "util_pct": None, "power_w": None, "power_limit_w": None}
        if lib.nvmlDeviceGetName(h, name, 96) == 0:
            g["name"] = name.value.decode("utf-8", "replace")
        if lib.nvmlDeviceGetTemperature(h, 0, ctypes.byref(temp)) == 0:
            g["temp_c"] = temp.value
        if lib.nvmlDeviceGetUtilizationRates(h, ctypes.byref(util)) == 0:
            g["util_pct"] = util.gpu
        if lib.nvmlDeviceGetPowerUsage(h, ctypes.byref(power)) == 0:
            g["power_w"] = power.value / 1000.0
        for fn in ("nvmlDeviceGetEnforcedPowerLimit", "nvmlDeviceGetPowerManagementLimit"):
            f = getattr(lib, fn, None)          # optional: missing on some drivers, never fatal
            if f is not None and f(h, ctypes.byref(limit)) == 0:
                g["power_limit_w"] = limit.value / 1000.0
                break
        return g

    def read(self):
        if self.nvml is not None:
            try:
                g = self._read_nvml()
                g["source"] = "NVML"
                return g
            except (OSError, AttributeError):
                self.nvml = None
        if self._smi_failed >= 3:       # no NVIDIA GPU / no nvidia-smi: stop spawning processes
            return None
        try:
            g = parse_smi(self._smi())
        except (OSError, ValueError, subprocess.SubprocessError):
            g = None
        if g is None:
            self._smi_failed += 1
            return None
        self._smi_failed = 0
        self.source = g["source"] = "nvidia-smi"
        return g


SMI_QUERY = "name,memory.used,memory.total,temperature.gpu,utilization.gpu,power.draw,power.limit"


def _run_smi():
    flags = 0x08000000 if os.name == "nt" else 0       # CREATE_NO_WINDOW: no console flash from a windowed exe
    return subprocess.run(["nvidia-smi", "--query-gpu=" + SMI_QUERY, "--format=csv,noheader,nounits"],
                          capture_output=True, text=True, timeout=5, creationflags=flags).stdout


def _num(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def parse_smi(text):
    line = (text or "").strip().splitlines()
    if not line:
        return None
    parts = [p.strip() for p in line[0].split(",")]
    if len(parts) < 7:
        return None
    used, total = _num(parts[1]), _num(parts[2])
    if used is None or total is None:
        return None
    t = _num(parts[3])
    u = _num(parts[4])
    return {"name": parts[0], "vram_used_mb": used, "vram_total_mb": total,
            "temp_c": int(t) if t is not None else None, "util_pct": int(u) if u is not None else None,
            "power_w": _num(parts[5]), "power_limit_w": _num(parts[6])}


# ----------------------------------------------------------------------------------------------- LM Studio
LMS_PROCESS_NAMES = ("lm studio.exe", "lms.exe", "lm-studio.exe", "lmstudio.exe")


def port_open(port, host="127.0.0.1", timeout=0.3):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def lmstudio_processes():
    try:
        import psutil
    except ImportError:
        return []
    found = []
    for p in psutil.process_iter(["name"]):
        n = (p.info.get("name") or "").lower()
        if n in LMS_PROCESS_NAMES:
            found.append(n)
    return sorted(set(found))


# ----------------------------------------------------------------------------------------------- stopping ComfyUI
def find_listener_pid(port):
    import psutil
    try:
        conns = psutil.net_connections(kind="tcp")
    except (psutil.AccessDenied, OSError):
        return None
    for c in conns:
        if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port and c.pid:
            return c.pid
    return None


def looks_like_comfy(name, cmdline):
    """Only ever stop something that is clearly ComfyUI (python running main.py / comfy, or ComfyUI desktop)."""
    name = (name or "").lower()
    cl = " ".join(cmdline or []).lower()
    if "comfyui" in name:
        return True
    if not name.startswith("python"):
        return False
    base = [os.path.basename((a or "").replace("\\", "/")).lower() for a in (cmdline or [])]
    return "comfy" in cl or "main.py" in base[1:]


def stop_comfy(url, grace=10.0):
    """Stop the local ComfyUI process listening on the URL's port. Returns (ok, message)."""
    if not is_local_url(url):
        return False, "ComfyUI is not on this PC; RenderWatch can only stop a local ComfyUI."
    import psutil
    port = urllib.parse.urlsplit(url).port or (443 if url.startswith("https") else 80)
    pid = find_listener_pid(port)
    if not pid:
        return False, "No process is listening on port %d." % port
    try:
        proc = psutil.Process(pid)
        name, cmd = proc.name(), proc.cmdline()
    except (psutil.Error, OSError) as e:
        return False, "Could not read process %d: %s" % (pid, e)
    if not looks_like_comfy(name, cmd):
        return False, "Port %d belongs to %s, which does not look like ComfyUI; not stopped." % (port, name)
    targets = [proc]
    try:
        targets += proc.children(recursive=True)
    except psutil.Error:
        pass
    for p in reversed(targets):
        try:
            p.terminate()
        except psutil.Error:
            pass
    gone, alive = psutil.wait_procs(targets, timeout=grace)
    for p in alive:
        try:
            p.kill()
        except psutil.Error:
            pass
    return True, "Stopped ComfyUI (%s, PID %d)." % (name, pid)


# ----------------------------------------------------------------------------------------------- monitor
@dataclass
class Event:
    kind: str          # batch_done | job_failed | lmstudio | temp | autostop_due | comfy_offline | comfy_online
    title: str
    text: str
    level: str = "info"   # info | warning | error


@dataclass
class Snapshot:
    at: float = 0.0
    online: bool = False
    error: str = ""
    running: list = field(default_factory=list)
    pending: list = field(default_factory=list)
    history: list = field(default_factory=list)
    system: dict = field(default_factory=dict)
    gpu: dict = None
    lmstudio_server: bool = False
    lmstudio_procs: list = field(default_factory=list)
    running_elapsed: float = None
    avg_job_seconds: float = None
    eta_seconds: float = None
    batch_total: int = 0
    batch_done: int = 0
    batch_failed: int = 0
    idle_seconds: float = None
    autostop_in: float = None

    @property
    def busy(self):
        return bool(self.running or self.pending)

    @property
    def lms_app_procs(self):
        """LM Studio processes other than the small lms.exe background daemon (which holds no model by itself)."""
        return [p for p in self.lmstudio_procs if p != "lms.exe"]

    @property
    def conflict(self):
        return self.online and (self.lmstudio_server or bool(self.lms_app_procs))

    @property
    def lms_daemon_only(self):
        return self.online and not self.conflict and "lms.exe" in self.lmstudio_procs


def fmt_secs(s):
    if s is None:
        return "-"
    s = int(round(s))
    if s < 60:
        return "%ds" % s
    if s < 3600:
        return "%dm %02ds" % (s // 60, s % 60)
    return "%dh %02dm" % (s // 3600, (s % 3600) // 60)


class Monitor:
    """Keeps state between polls. update() is pure given its inputs (clock is passed in) so it is easy to test."""

    def __init__(self, settings):
        self.settings = clean_settings(settings)
        self.seen_history = None          # set of prompt ids already reported
        self.was_online = None
        self.was_busy = False
        self.batch_ids = set()
        self.batch_start = None
        self.batch_failed = 0
        self.running_seen = {}            # prompt id -> first time we saw it running
        self.idle_since = None
        self.autostop_fired = False
        self.lms_warned = False
        self.temp_warned = False

    def set_settings(self, settings):
        self.settings = clean_settings(settings)
        self.autostop_fired = False

    def reset_idle(self, now):
        self.idle_since = now
        self.autostop_fired = False

    def update(self, now, online, raw, error="", gpu=None, lms_server=False, lms_procs=()):
        s = self.settings
        snap = Snapshot(at=now, online=online, error=error, gpu=gpu, lmstudio_server=bool(lms_server),
                        lmstudio_procs=list(lms_procs or []))
        events = []
        if not online:
            if self.was_online:
                events.append(Event("comfy_offline", "ComfyUI stopped", "ComfyUI is not answering any more.", "warning"))
            self.was_online = False
            self.was_busy = False
            self.batch_ids.clear()
            self.batch_failed = 0
            self.running_seen.clear()
            self.idle_since = None
            self.autostop_fired = False
            self.seen_history = None
            self.lms_warned = False
            self._temp(snap, events)
            return snap, events
        if self.was_online is False:
            events.append(Event("comfy_online", "ComfyUI is running", "RenderWatch is connected.", "info"))
        self.was_online = True

        snap.running, snap.pending = parse_queue(raw.get("queue"))
        hist = raw.get("history")
        snap.history = parse_history(hist) if hist is not None else []
        snap.system = parse_system(raw.get("system"))
        busy = snap.busy

        # new finished jobs (only after the first poll, so old history never alerts)
        hist_ids = {j["id"] for j in snap.history}
        new_jobs = []
        if hist is not None:
            if self.seen_history is None:
                self.seen_history = set(hist_ids)
            else:
                new_jobs = [j for j in snap.history if j["id"] not in self.seen_history]
                self.seen_history |= hist_ids
                if len(self.seen_history) > 5000:
                    self.seen_history = set(hist_ids)
        for j in reversed(new_jobs):
            if j["status"] == "error":
                if self.batch_ids or busy:
                    self.batch_failed += 1
                if s["notify_failed"]:
                    events.append(Event("job_failed", "ComfyUI job failed",
                                        "Job #%s failed. %s" % (j["number"], j["error"] or ""), "error"))

        # batch tracking: a batch is every job seen between "queue became busy" and "queue empty"
        current = {x["id"] for x in snap.running + snap.pending}
        if busy:
            if not self.was_busy:
                self.batch_start = now
                self.batch_failed = sum(1 for j in new_jobs if j["status"] == "error")
            self.batch_ids |= current
        for pid in list(self.running_seen):
            if pid not in {x["id"] for x in snap.running}:
                del self.running_seen[pid]
        for x in snap.running:
            self.running_seen.setdefault(x["id"], now)

        done_ids = self.batch_ids - current
        snap.batch_total = len(self.batch_ids)
        snap.batch_done = len(done_ids)
        snap.batch_failed = self.batch_failed

        if self.was_busy and not busy:
            total = len(self.batch_ids) or len(new_jobs)
            took = now - self.batch_start if self.batch_start else None
            failed = self.batch_failed
            if s["notify_batch_done"]:
                if failed:
                    text = "%d job%s finished, %d failed, in %s." % (total, "" if total == 1 else "s", failed, fmt_secs(took))
                else:
                    text = "%d job%s finished in %s. Queue is empty." % (total, "" if total == 1 else "s", fmt_secs(took))
                events.append(Event("batch_done", "Render batch finished", text, "warning" if failed else "info"))
            snap.batch_total = total
            snap.batch_done = total
            self.batch_ids.clear()
            self.batch_failed = 0
            self.batch_start = None
        elif not self.was_busy and not busy and s["notify_batch_done"]:
            quick = [j for j in new_jobs if j["status"] != "error"]
            if quick:                              # whole job(s) ran between two polls
                n = len(quick)
                events.append(Event("batch_done", "Render finished",
                                    "%d job%s finished. Queue is empty." % (n, "" if n == 1 else "s"), "info"))
        self.was_busy = busy

        # timing
        durations = [j["seconds"] for j in snap.history if j["seconds"] and j["status"] == "success"][:10]
        snap.avg_job_seconds = sum(durations) / len(durations) if durations else None
        if snap.running:
            first = self.running_seen.get(snap.running[0]["id"], now)
            snap.running_elapsed = now - first
            if snap.avg_job_seconds:
                left_current = max(snap.avg_job_seconds - snap.running_elapsed, 0)
                snap.eta_seconds = left_current + snap.avg_job_seconds * len(snap.pending)

        # idle / auto-stop
        if busy:
            self.idle_since = None
            self.autostop_fired = False
        elif self.idle_since is None:
            self.idle_since = now
        snap.idle_seconds = None if busy else now - self.idle_since
        if s["autostop_enabled"] and not busy:
            left = s["autostop_minutes"] * 60 - snap.idle_seconds
            snap.autostop_in = max(left, 0)
            if left <= 0 and not self.autostop_fired:
                self.autostop_fired = True
                events.append(Event("autostop_due", "Auto-stop ComfyUI",
                                    "ComfyUI has been idle for %s." % fmt_secs(snap.idle_seconds), "warning"))

        # LM Studio alongside ComfyUI
        if snap.conflict:
            if not self.lms_warned and s["notify_lmstudio"]:
                what = "LM Studio server is up on port %d" % s["lmstudio_port"] if snap.lmstudio_server \
                    else "LM Studio (%s) is running" % ", ".join(snap.lms_app_procs)
                events.append(Event("lmstudio", "LM Studio and ComfyUI are both running",
                                    what + " while ComfyUI is running. Stop one of them.", "warning"))
            self.lms_warned = True
        else:
            self.lms_warned = False

        self._temp(snap, events)
        return snap, events

    def _temp(self, snap, events):
        t = (snap.gpu or {}).get("temp_c")
        limit = self.settings["temp_alert_c"]
        if t is None:
            return
        if t >= limit and not self.temp_warned:
            self.temp_warned = True
            if self.settings["notify_temp"]:
                events.append(Event("temp", "GPU is hot", "GPU temperature is %d °C (alert at %d °C)." % (t, limit), "warning"))
        elif t <= limit - 5:
            self.temp_warned = False
