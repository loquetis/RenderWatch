"""Fake ComfyUI API data and a tiny fake ComfyUI HTTP server for tests and the demo screenshot."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

T0 = 1_764_400_000_000  # ms


def qitem(number, pid, nodes=12):
    return [number, pid, {str(i): {"class_type": "X"} for i in range(nodes)}, {"client_id": "abc"}, ["9"]]


def hist_entry(number, pid, start_ms, secs, status="success", files=1, error=None):
    msgs = [["execution_start", {"prompt_id": pid, "timestamp": start_ms}],
            ["execution_cached", {"nodes": [], "prompt_id": pid, "timestamp": start_ms + 5}]]
    if status == "success":
        msgs.append(["execution_success", {"prompt_id": pid, "timestamp": start_ms + int(secs * 1000)}])
    elif status == "error":
        msgs.append(["execution_error", {"prompt_id": pid, "timestamp": start_ms + int(secs * 1000), "node_type": error[0],
                                         "exception_message": error[1], "node_id": "7"}])
    else:
        msgs.append(["execution_interrupted", {"prompt_id": pid, "timestamp": start_ms + int(secs * 1000)}])
    outs = {"9": {"images": [{"filename": "ComfyUI_%05d_.png" % (number * 10 + k), "subfolder": "", "type": "output"}
                             for k in range(files)]}} if status == "success" else {}
    return {"prompt": [number, pid, {}, {}, ["9"]], "outputs": outs,
            "status": {"status_str": status, "completed": status == "success", "messages": msgs}, "meta": {}}


def system_stats():
    return {"system": {"os": "nt", "comfyui_version": "0.3.68", "python_version": "3.12.10 (tags/v3.12.10)",
                       "pytorch_version": "2.8.0+cu128", "embedded_python": True},
            "devices": [{"name": "cuda:0 NVIDIA GeForce RTX 3070 : cudaMallocAsync", "type": "cuda", "index": 0,
                         "vram_total": 8589410304, "vram_free": 9000000000}]}


class FakeComfy:
    """Serve whatever is in .queue / .history / .system on 127.0.0.1:<random port>."""

    def __init__(self):
        self.queue = {"queue_running": [], "queue_pending": []}
        self.history = {}
        self.system = system_stats()
        self.hits = []
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                fake.hits.append(self.path)
                path = self.path.split("?")[0]
                body = {"/queue": fake.queue, "/history": fake.history, "/system_stats": fake.system}.get(path)
                if body is None:
                    self.send_response(404); self.end_headers(); return
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        self.url = "http://127.0.0.1:%d" % self.port
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
