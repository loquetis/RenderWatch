# PyInstaller spec: one-file, windowed RenderWatch.exe (PySide6 / Qt, no web UI).
# Build:  pyinstaller --noconfirm --clean RenderWatch.spec   (or run build.ps1)
a = Analysis(
    ['app.py'],
    pathex=['.'],
    hiddenimports=['core', 'psutil'],
    excludes=['tkinter', 'unittest', 'pydoc', 'test', 'numpy',
              'PySide6.QtWebEngineCore', 'PySide6.QtWebEngineWidgets', 'PySide6.QtQml', 'PySide6.QtQuick',
              'PySide6.QtMultimedia', 'PySide6.Qt3DCore', 'PySide6.QtPdf', 'PySide6.QtCharts', 'PySide6.QtSql',
              'PySide6.QtOpenGL', 'PySide6.QtSvg', 'PySide6.QtDBus'],
)
# drop big Qt pieces the app never uses (keeps the exe small and quick to start)
_skip = ('Qt6WebEngine', 'Qt6Quick', 'Qt6Qml', 'Qt6Pdf', 'Qt6Multimedia', 'Qt63D', 'Qt6Charts', 'Qt6VirtualKeyboard',
         'opengl32sw', 'Qt6Designer', 'Qt6ShaderTools', 'Qt6Sql', 'qtwebengine', 'translations')
a.binaries = [b for b in a.binaries if not any(s.lower() in b[0].lower() for s in _skip)]
a.datas = [d for d in a.datas if not any(s.lower() in d[0].lower() for s in _skip)]
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [],
    name='RenderWatch',
    console=False,
    icon='renderwatch.ico',
    upx=False,
    version='version_info.txt',
)
