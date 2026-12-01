# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for Board Game Library
# Build with:  pyinstaller BoardGameLibrary.spec

from PyInstaller.utils.hooks import collect_data_files

block_cipher = None

a = Analysis(
    ['app.pyw'],
    pathex=[],
    binaries=[],
    datas=[
        # Bundle certifi's cacert.pem so HTTPS works on every machine,
        # not just the one the app was compiled on.
        *collect_data_files('certifi'),
        # tkcalendar's arrow/today icons, and babel's locale data it needs at import time —
        # both are plain package data PyInstaller's static analysis won't find on its own.
        *collect_data_files('tkcalendar'),
        *collect_data_files('babel'),
        # Window/title-bar icon, loaded at runtime via iconbitmap().
        ('icon.ico', '.'),
        # Recap card: the Powered by BGG logo BoardGameGeek's terms require, and the app icon.
        ('assets/powered-by-bgg.png', 'assets'),
        ('assets/app-icon.png', 'assets'),
    ],
    hiddenimports=[
        'PIL._tkinter_finder',
        'PIL.Image',
        'PIL.ImageTk',
        'certifi',
        'tkcalendar',
        'babel.numbers',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # Trim heavy packages we never import
        'matplotlib', 'numpy', 'pandas', 'scipy',
        'IPython', 'notebook', 'pytest',
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='BoardGameLibrary',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,          # UPX off: avoids AV false-positives
    console=False,      # No console window (matches .pyw behaviour)
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='icon.ico',
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='BoardGameLibrary',
)
