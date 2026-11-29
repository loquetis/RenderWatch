# Builds dist\RenderWatch.exe with the shared build venv (adds PySide6-Essentials + psutil to it if missing).
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$venv = 'C:\Users\corey\workspace\buildtools\pyenv315'
$py = "$venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    python -m venv $venv
    & $py -m pip install --disable-pip-version-check pyinstaller
}
& $py -c "import PySide6, psutil" 2>$null
if ($LASTEXITCODE -ne 0) {
    & $py -m pip install --disable-pip-version-check -r requirements.txt
}
& $py -m PyInstaller --noconfirm --clean --distpath dist --workpath build RenderWatch.spec
Get-FileHash dist\RenderWatch.exe -Algorithm SHA256
