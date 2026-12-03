# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for building the standalone Windows FlowPilot desktop bundle."""

from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent
SRC = ROOT / "src"

a = Analysis(
    [str(SRC / "flowpilot" / "__main__.py")],
    pathex=[str(SRC)],
    binaries=[],
    datas=[
        (str(ROOT / "LICENSE"), "."),
        (str(ROOT / "LICENSE-APACHE"), "."),
        (str(ROOT / "LICENSE-MIT"), "."),
        (str(ROOT / "NOTICE"), "."),
        (str(ROOT / "THIRD_PARTY_NOTICES.md"), "."),
    ],
    hiddenimports=[
        "flowpilot",
        "flowpilot.onboarding",
        "flowpilot.tray",
        "flowpilot.user_settings",
        "flowpilot.win32_input",
        "pycaw",
        "pycaw.pycaw",
        "pywinauto",
        "win32api",
        "win32com.client",
        "win32con",
        "win32gui",
        "win32process",
        "pythoncom",
        "winrt.windows.media.ocr",
        "winrt.windows.graphics.imaging",
        "winrt.windows.storage.streams",
        "playwright.sync_api",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "ruff"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="FlowPilot",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="FlowPilot",
)
