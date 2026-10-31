"""Current-user Windows package metadata; no app-name or executable-name table."""

import ctypes
import os
import re
import xml.etree.ElementTree as ET
from ctypes import wintypes
from pathlib import Path


def package_paths(family):
    if os.name != "nt":
        return ()
    kernel = ctypes.WinDLL("kernel32")
    find = kernel.FindPackagesByPackageFamily
    find.argtypes = [wintypes.LPCWSTR, wintypes.UINT, ctypes.POINTER(wintypes.UINT), ctypes.POINTER(wintypes.LPWSTR),
                     ctypes.POINTER(wintypes.UINT), wintypes.LPWSTR, ctypes.POINTER(wintypes.UINT)]
    find.restype = wintypes.LONG
    count, length = wintypes.UINT(), wintypes.UINT()
    status = find(family, 0x10, ctypes.byref(count), None, ctypes.byref(length), None, None)
    if status != 122 or not 0 < count.value <= 64 or not 0 < length.value <= 131072:
        return ()
    names = (wintypes.LPWSTR * count.value)()
    buffer = ctypes.create_unicode_buffer(length.value)
    if find(family, 0x10, ctypes.byref(count), names, ctypes.byref(length), buffer, None) != 0:
        return ()
    get_path = kernel.GetPackagePathByFullName
    get_path.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.UINT), wintypes.LPWSTR]
    get_path.restype = wintypes.LONG
    paths = []
    for full_name in names[:count.value]:
        size = wintypes.UINT()
        if get_path(full_name, ctypes.byref(size), None) != 122 or not 0 < size.value <= 32768:
            continue
        value = ctypes.create_unicode_buffer(size.value)
        if get_path(full_name, ctypes.byref(size), value) == 0:
            paths.append(Path(value.value))
    return tuple(paths)


def package_executable(app_id, *, paths=None):
    match = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9.-]*_[A-Za-z0-9]{13})!([A-Za-z0-9][A-Za-z0-9_.]{0,63})", app_id)
    if not match:
        return ""
    candidates = set()
    try:
        for registered in (paths or package_paths)(match[1]):
            try:
                root = Path(registered).resolve(strict=True)
                manifest = root / "AppxManifest.xml"
                if manifest.stat().st_size > 1048576:
                    continue
                raw = manifest.read_bytes()
                if re.search(rb"<!DOCTYPE|<!ENTITY", raw, re.I):
                    continue
                applications = [node for node in ET.fromstring(raw).iter() if node.tag.rsplit("}", 1)[-1] == "Application"]
                selected = [node for node in applications if node.get("Id") == match[2] and node.get("Executable")]
                if len(selected) != 1:
                    continue
                relative = selected[0].get("Executable")
                canonical = relative.replace("\\", "/").casefold()
                if sum((node.get("Executable") or "").replace("\\", "/").casefold() == canonical for node in applications) != 1:
                    continue  # A shared host path cannot identify which application is running.
                executable = (root / relative).resolve(strict=True)
                if executable.is_relative_to(root) and executable.is_file() and executable.suffix.casefold() == ".exe":
                    candidates.add(str(executable))
            except (OSError, ValueError, ET.ParseError):
                continue
    except (OSError, AttributeError, TypeError):
        return ""
    return candidates.pop() if len(candidates) == 1 else ""
