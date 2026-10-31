# Third-party notices

Original FlowPilot material is MIT OR Apache-2.0. Dependencies retain their own terms; the offer does not relicense them. This table records the clean installed locked environment, including development tools, reviewed 30 October 2026. Full available upstream notices are preserved in `third_party/licenses/` and included in source/wheel license metadata. Application artifacts contain FlowPilot and notices; dependencies are installed separately.

## Release blockers and provenance limits

**MouseInfo 0.1.3** is a transitive PyAutoGUI dependency whose exact source metadata declares GPLv3+. Its source archive omits a license file; the author's upstream LICENSE is GPLv3. Do not describe the combined dependency stack as MIT/Apache-only. Before public release, resolve this dependency/redistribution question by replacing or removing the dependency in a verified way, obtaining compatible rights, or establishing an appropriate distribution/license scope. No removal or relicensing is silently performed here.

PyMsgBox metadata has an old GPL classifier but its installed license text is BSD-style; retain the actual notice and review that mismatch. PyGetWindow's source and installed distributions omit a license text; its declared BSD license does not replace exact-release notice/provenance verification. The seven WinRT 3.2.1 source distributions also omit notices; their shared MIT notice is preserved from the exact upstream `v3.2.1` tag. A metadata scan is not legal certification.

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
| MouseInfo | 0.1.3 | GPLv3+ | Copied 1 notice(s) |
| packaging | 26.3 | Apache-2.0 OR BSD-2-Clause | Copied 3 notice(s) |
| pillow | 13.0.0 | MIT-CMU | Copied 1 notice(s) |
| playwright | 1.63.0 | Apache-2.0 | Copied 8 notice(s) |
| pluggy | 1.6.0 | MIT | Copied 1 notice(s) |
| psutil | 7.2.2 | BSD-3-Clause | Copied 1 notice(s) |
| PyAutoGUI | 0.9.54 | BSD | Copied 1 notice(s) |
| pycaw | 20260927 | MIT | Copied 1 notice(s) |
| pyee | 13.0.1 | MIT | Copied 1 notice(s) |
| PyGetWindow | 0.0.9 | BSD | Exact-release text not verified |
| Pygments | 2.21.0 | BSD-2-Clause | Copied 1 notice(s) |
| PyMsgBox | 2.0.1 | See bundled full license text (metadata also has a conflicting GPL classifier) | Copied 1 notice(s) |
| pyperclip | 1.11.0 | BSD | Copied 1 notice(s) |
| PyRect | 0.2.0 | BSD | Copied 1 notice(s) |
| PyScreeze | 1.0.1 | MIT | Copied 1 notice(s) |
| pytesseract | 0.3.13 | Apache License 2.0 | Copied 1 notice(s) |
| pytest | 9.1.1 | MIT | Copied 1 notice(s) |
| python-dotenv | 1.2.4 | BSD-3-Clause | Copied 1 notice(s) |
| pytweening | 1.2.0 | MIT | Copied 1 notice(s) |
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

Sources: [MouseInfo setup metadata](https://pypi.org/project/MouseInfo/0.1.3/), [upstream GPL license](https://github.com/asweigart/mouseinfo/blob/master/LICENSE.txt), [PyMsgBox notice](https://github.com/asweigart/PyMsgBox/blob/master/LICENSE.txt), [PyWinRT 3.2.1 shared notice](https://github.com/pywinrt/pywinrt/blob/v3.2.1/LICENSE).
