# Third-party notices

Original FlowPilot material is MIT OR Apache-2.0. Dependencies retain their own terms; the offer does not relicense them. This table records the clean installed locked environment, including development tools, updated 27 November 2026 after replacing PyAutoGUI with FlowPilot's native Win32 `SendInput` adapter (`win32_input.py`). Full available upstream notices are preserved in `third_party/licenses/` and included in source/wheel license metadata. Application artifacts contain FlowPilot and notices; dependencies are installed separately.

## Licensing clearance and provenance notes

FlowPilot no longer depends on **PyAutoGUI** or its transitive packages (**MouseInfo 0.1.3** [GPLv3+], **PyGetWindow 0.0.9** [missing exact-release notice], **PyMsgBox 2.0.1** [conflicting GPL classifier], `pyperclip`, `PyRect`, `PyScreeze`, `pytweening`). Native keyboard and mouse dispatch uses Windows' built-in `user32.SendInput` API directly inside `src/flowpilot/win32_input.py`.

All 34 remaining locked Python dependencies carry permissive or weak-copyleft file-scoped licenses (MIT, Apache-2.0, BSD, PSF-2.0, MPL-2.0 for `certifi`) with full notices preserved in `third_party/licenses/`. The seven WinRT 3.2.1 source distributions omit notices in their wheels; their shared MIT notice is preserved verbatim from the exact upstream `v3.2.1` tag. A metadata scan is not legal certification.

## Inventory

| Package | Version | Declared license | Notice status |
|---|---|---|---|
| anyio | 4.15.1 | MIT | Copied 1 notice(s) |
| certifi | 2026.10.19 | MPL-2.0 | Copied 1 notice(s) |
| colorama | 0.4.6 | License :: OSI Approved :: BSD License | Copied 1 notice(s) |
| comtypes | 1.4.17 | MIT | Copied 1 notice(s) |
| greenlet | 3.5.6 | MIT AND PSF-2.0 | Copied 2 notice(s) |
| h11 | 0.16.0 | MIT | Copied 1 notice(s) |
| httpcore | 1.0.9 | BSD-3-Clause | Copied 1 notice(s) |
| httpx | 0.28.1 | BSD-3-Clause | Copied 1 notice(s) |
| idna | 3.20 | BSD-3-Clause | Copied 1 notice(s) |
| iniconfig | 2.3.1 | MIT | Copied 1 notice(s) |
| packaging | 26.3 | Apache-2.0 OR BSD-2-Clause | Copied 3 notice(s) |
| pillow | 13.0.0 | MIT-CMU | Copied 1 notice(s) |
| playwright | 1.63.0 | Apache-2.0 | Copied 8 notice(s) |
| pluggy | 1.6.0 | MIT | Copied 1 notice(s) |
| psutil | 7.2.2 | BSD-3-Clause | Copied 1 notice(s) |
| pycaw | 20260927 | MIT | Copied 1 notice(s) |
| pyee | 13.0.1 | MIT | Copied 1 notice(s) |
| Pygments | 2.21.0 | BSD-2-Clause | Copied 1 notice(s) |
| pytesseract | 0.3.13 | Apache License 2.0 | Copied 1 notice(s) |
| pytest | 9.1.1 | MIT | Copied 1 notice(s) |
| python-dotenv | 1.2.4 | BSD-3-Clause | Copied 1 notice(s) |
| pywin32 | 312 | PSF | Copied 16 notice(s) |
| pywinauto | 0.6.9 | BSD 3-clause | Copied 1 notice(s) |
| ruff | 0.17.0 | MIT | Copied 1 notice(s) |
| Send2Trash | 1.8.3 | BSD License | Copied 1 notice(s) |
| six | 1.17.0 | MIT | Copied 1 notice(s) |
| typing_extensions | 4.16.0 | PSF-2.0 | Copied 1 notice(s) |
| winrt-runtime | 3.2.1 | MIT | Shared exact-tag upstream notice |
| winrt-Windows.Foundation | 3.2.1 | MIT | Shared exact-tag upstream notice |
| winrt-Windows.Foundation.Collections | 3.2.1 | MIT | Shared exact-tag upstream notice |
| winrt-Windows.Globalization | 3.2.1 | MIT | Shared exact-tag upstream notice |
| winrt-Windows.Graphics.Imaging | 3.2.1 | MIT | Shared exact-tag upstream notice |
| winrt-Windows.Media.Ocr | 3.2.1 | MIT | Shared exact-tag upstream notice |
| winrt-Windows.Storage.Streams | 3.2.1 | MIT | Shared exact-tag upstream notice |

## External products and assets

Codex, Antigravity/agy, Wispr Desktop, Chrome, Windows/Tk/Tesseract and cloud models are external products. This source/wheel does not bundle their executables, account credentials or model weights. Playwright downloads a browser separately; distributing that browser inside a future installer requires reviewing its own license/third-party notices. Model/API access remains subject to provider terms. Segoe UI is a system font referenced by name, not a redistributed font file. No personal screenshot, launch video, logo pack or artwork is included in this candidate.

Code-of-conduct text is adapted from Contributor Covenant 2.1 under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/); see CODE_OF_CONDUCT.md. The reporting-contact paragraph was adapted. Preserve that attribution.

AI-assisted provenance: Rohit confirmed building with Codex, Zcode and Grok bot. That is not proof that every generated fragment has exclusive rights or that every provider agreement has been reviewed. The audit found no standalone vendored model/source tree in the authored package; it cannot certify all original-code provenance. Preserve any future borrowed-code notices and record origins.

Sources: [PyWinRT 3.2.1 shared notice](https://github.com/pywinrt/pywinrt/blob/v3.2.1/LICENSE).
