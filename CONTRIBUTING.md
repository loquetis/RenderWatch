# Contributing to RenderWatch

Thanks for helping improve RenderWatch. By participating, you agree to follow the [Code of Conduct](CODE_OF_CONDUCT.md).

## Report bugs and suggest features

Use [GitHub Issues](https://github.com/loquetis/RenderWatch/issues):

- **Bugs:** open a [bug report](https://github.com/loquetis/RenderWatch/issues/new?template=bug_report.yml). Include the RenderWatch version (`python app.py --version` or the About/footer text), Windows version, steps to reproduce, expected vs actual behavior, and logs or screenshots if you have them. The log file is `%APPDATA%\RenderWatch\renderwatch.log`.
- **Features:** open a [feature request](https://github.com/loquetis/RenderWatch/issues/new?template=feature_request.yml) and describe the problem you want solved.

Do **not** open a public issue for a security problem. Follow [SECURITY.md](SECURITY.md) instead.

## Development setup

RenderWatch is a Windows tray app (Python 3, PySide6). From a clone of the repo:

```powershell
python -m pip install -r requirements.txt
python app.py                 # open the window
python app.py --background    # start in the tray with no window
```

`core.py` has no Qt imports, so engine tests can run without the UI. Settings and logs live in `%APPDATA%\RenderWatch` (`settings.json`, `renderwatch.log`). Set `RENDERWATCH_DATA` to use another folder.

## Tests

From the repo root:

```powershell
python -m unittest tests.test_core -v
$env:QT_QPA_PLATFORM='offscreen'; python -m unittest tests.test_ui -v
python tests\test_windows.py
```

- `tests.test_core` covers the engine, a fake ComfyUI server, and auto-stop safety.
- `tests.test_ui` covers the window, settings, and the poller thread (headless Qt).
- `tests\test_windows.py` is Windows-only and read-only (NVML vs `nvidia-smi`, mutex, LM Studio probe).

## Build

```powershell
.\build.ps1
```

This produces `dist\RenderWatch.exe`. You can also run PyInstaller with `RenderWatch.spec` after installing `requirements.txt`.

## Pull requests

1. Fork [loquetis/RenderWatch](https://github.com/loquetis/RenderWatch) and create a branch from `main`.
2. Make a focused change. Keep `core.py` free of Qt so the engine stays unit-testable.
3. Run the tests that apply to your change.
4. Open a pull request against `main` and fill in the pull request template.

Match the existing Python style in the files you edit (module docstrings, 4-space indent). Keep changes small and describe why they are needed.
