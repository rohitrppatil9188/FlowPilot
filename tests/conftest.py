import tkinter as tk

import pytest

from flowpilot.platform import enable_dpi_awareness

# Match the executable entry point before any native libraries initialize.
enable_dpi_awareness()


def pytest_collection_modifyitems(items):
    for item in items:
        if "tk_root" in item.fixturenames or item.path.name == "test_native_input.py":
            item.add_marker(pytest.mark.gui)
        if item.path.name == "test_browser_bindings.py":
            item.add_marker(pytest.mark.browser)


@pytest.fixture(scope="session")
def tk_root():
    from flowpilot.platform import enable_dpi_awareness

    enable_dpi_awareness()
    # Tk recommends one interpreter; each palette is an independent Toplevel.
    root = tk.Tk()
    root.withdraw()
    yield root
    root.destroy()
