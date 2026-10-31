"""Bounded, cached publisher/product evidence for versioned launcher layouts."""

import json
import os
import re
import subprocess
from functools import lru_cache
from pathlib import Path

_SIGNER_SCRIPT = r"""$ErrorActionPreference='Stop'
$request=[Console]::In.ReadToEnd() | ConvertFrom-Json
$signature=Get-AuthenticodeSignature -LiteralPath $request.path
if ($signature.Status -eq 'Valid' -and $signature.SignerCertificate) {
    [Console]::Write($signature.SignerCertificate.Thumbprint)
}
"""


@lru_cache(maxsize=128)
def _signed_product(path, signature):
    # The signature cache key includes both link and file identity/mtime/size.
    # Mutable installation metadata therefore never inherits an old trust result.
    if os.name != "nt":
        return None
    try:
        import pywintypes
        import win32api
    except ImportError:
        return None
    try:
        translations = win32api.GetFileVersionInfo(path, r"\VarFileInfo\Translation")
        company = product = ""
        for language, codepage in translations[:8]:
            prefix = f"\\StringFileInfo\\{language:04x}{codepage:04x}\\"
            company = win32api.GetFileVersionInfo(path, prefix + "CompanyName").strip().casefold()
            product = win32api.GetFileVersionInfo(path, prefix + "ProductName").strip().casefold()
            if company and product:
                break
        if not company or not product:
            return None
        powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / (
            "System32/WindowsPowerShell/v1.0/powershell.exe")
        result = subprocess.run([str(powershell), "-NoLogo", "-NoProfile", "-NonInteractive",
                                 "-Command", _SIGNER_SCRIPT],
            input=json.dumps({"path": path}, ensure_ascii=True).encode("ascii"),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=4, check=False,
            creationflags=subprocess.CREATE_NO_WINDOW)
        thumbprint = result.stdout.decode("ascii").strip().casefold()
        if result.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40,128}", thumbprint):
            return None
        return company, product, thumbprint
    except (OSError, ValueError, AttributeError, subprocess.TimeoutExpired, pywintypes.error):
        return None


def matching_signed_product(first, second):
    from .apps import _file_signature

    try:
        first_identity = _signed_product(str(first), _file_signature(first))
        return bool(first_identity and first_identity == _signed_product(str(second), _file_signature(second)))
    except RuntimeError:
        return False
