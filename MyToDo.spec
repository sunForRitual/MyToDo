# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['mytodo.py'],
    pathex=[],
    binaries=[],
    datas=[('fonts/SpaceGrotesk.ttf', 'fonts'), ('fonts/IBMPlexSans.ttf', 'fonts'), ('logo.ico', '.'), ('最大化.png', '.'), ('设置.png', '.')],
    hiddenimports=['pystray._win32', 'six.moves.queue'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['matplotlib', 'pandas', 'scipy', 'numpy', 'sympy', 'statsmodels', 'sklearn', 'joblib',
              'PyQt5', 'PyQt6', 'PySide2', 'PySide6', 'wx', 'kivy',
              'selenium', 'undetected_chromedriver', 'playwright', 'pyautogui', 'pywinauto', 'uiautomation', 'pynput',
              'win32com', 'pythonwin', 'win32api', 'win32gui', 'win32con', 'win32clipboard', 'win32ui', 'win32process', 'pywin32',
              'notebook', 'jupyter', 'IPython', 'ipykernel', 'tornado', 'zmq',
              'pygame', 'cryptography', 'lxml', 'bs4', 'requests', 'urllib3', 'certifi',
              'psutil', 'pythonnet', 'markupsafe', 'clr'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    name='MyToDo',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['logo.ico'],
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='MyToDo',
)
