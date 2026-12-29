# RenderWatch

A small Windows tray app that keeps an eye on **ComfyUI** renders and your **NVIDIA GPU**. It is a native Qt window (PySide6), not a web page.

![RenderWatch](screenshot.png)

## What it shows
- **ComfyUI status** from its API (`/queue`, `/history`, `/system_stats`, default `http://127.0.0.1:8188`): running and pending jobs, progress through the current batch ("Batch: 2 of 9 done"), time on the current job, average time per job, an ETA for the queue, and the recent job history with results, run times and error messages.
- A clear **"ComfyUI not running"** state when nothing answers. RenderWatch keeps checking and reconnects on its own.
- **GPU**: VRAM used / total, temperature, load and power, read through NVML (the driver's `nvml.dll`) every 2.5 s, with `nvidia-smi` as a fallback.

## Alerts (Windows notifications from the tray icon)
- A batch finished and the queue is empty (with how many jobs and how long it took, and how many failed).
- A job failed (with the node and the error).
- **LM Studio and ComfyUI are running at the same time** (the LM Studio server answers on port 1235, or the LM Studio app is open). A yellow banner also stays in the window while both are up. The small `lms.exe` background daemon on its own holds no model, so it only shows a note at the bottom of the window.
- GPU temperature over a limit (85 °C by default).

Each alert can be turned off in **Settings**.

## Auto-stop (off by default)
RenderWatch can shut ComfyUI down after it has been idle for N minutes. Turning it on asks for confirmation. When the time is up you get a 30-second countdown with **Cancel** and **Stop now**, and it never stops a ComfyUI that picked up new work in the meantime. It only stops a ComfyUI on this PC, and only a process that clearly is ComfyUI (python running ComfyUI's `main.py`, or the ComfyUI desktop app) listening on the ComfyUI port. You can also stop ComfyUI by hand from the window or the tray menu.

## Using it
- Closing the window keeps RenderWatch in the tray (you can change that in Settings). Click the tray icon to open it again; right-click for Open ComfyUI, Settings, Stop ComfyUI and Quit.
- The tray icon color shows the state: gray means offline, blue idle, green rendering, yellow a warning, red the last job failed.
- `RenderWatch.exe --background` starts it in the tray without opening the window (handy for a Startup shortcut).
- Only one copy runs (named mutex `Local\RenderWatch-single-instance`). Starting it again just brings the window up.
- Settings and the log live in `%APPDATA%\RenderWatch` (`settings.json`, `renderwatch.log`).

## Build
```powershell
.\build.ps1          # uses the build venv set at the top of build.ps1, adds PySide6-Essentials + psutil if missing
# -> dist\RenderWatch.exe (one file, windowed)
```

## Tests
```powershell
python -m unittest tests.test_core -v                         # engine, fake ComfyUI server, auto-stop safety
$env:QT_QPA_PLATFORM='offscreen'; python -m unittest tests.test_ui -v   # window, settings, end-to-end with the poller thread
python tests\test_windows.py                                  # real NVML vs nvidia-smi, mutex, LM Studio probe (read-only)
python tests\make_screenshot.py                               # demo-data screenshot.png + renderwatch.ico
```

## Notes
- ComfyUI only sends per-step progress over its websocket to the client that queued the job, so RenderWatch shows batch progress and a time estimate from your recent jobs instead of a step counter.
- RenderWatch never sends anything anywhere. It only talks to ComfyUI's URL and reads local GPU and process info.

MIT License. See [LICENSE](LICENSE).

## Download
Portable Windows build: https://www.coreydblackwell.com/apps/renderwatch/

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) and the [Code of Conduct](CODE_OF_CONDUCT.md).

