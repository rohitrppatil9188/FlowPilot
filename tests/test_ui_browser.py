import threading

import pytest

from flowpilot.browser import BrowserTools, validate_url
from flowpilot.models import AutomationError


@pytest.mark.parametrize(
    "url", ["file:///C:/secret", "javascript:alert(1)", "https://user:pass@example.com", "chrome://settings"]
)
def test_rejects_unsafe_urls(url):
    with pytest.raises(AutomationError):
        validate_url(url)


def test_palette_lifecycle(tk_root):
    import tkinter as tk

    from flowpilot.config import Config
    from flowpilot.ui import Palette

    root = tk.Toplevel(tk_root)
    app = Palette(root, Config(selector="deterministic"), start_worker=False, register_hotkeys=False)
    root.update()
    assert app.entry.winfo_exists()
    assert "Wispr" in app.hint.cget("text")
    app.consume({"status": "verified", "step": 1, "detail": "Window opened"})
    assert "Window opened" in app.log.get("1.0", "end")
    app.close()


@pytest.mark.integration
def test_managed_browser_local_fixture(tmp_path):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-type", "text/html")
            self.end_headers()
            self.wfile.write(
                b"<label>Project<input id=\"p\"></label><button onclick=\"this.textContent='Saved';document.getElementById('out').textContent='Saved'\">Save</button><p id=\"out\"></p>"
            )

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    b = BrowserTools(tmp_path, headless=True)
    try:
        assert b.navigate(f"http://127.0.0.1:{server.server_port}").verified
        field = b.candidates("browser_fill", "Project")[0]
        assert b.execute("browser_fill", {**field, "text": "Rohit"}).verified
        button = b.candidates("browser_click", "Save")[0]
        assert b.execute("browser_click", button).verified
        assert b.page.locator("#out").inner_text() == "Saved"
        b.page.set_content(
            '<label>Project<input value="private text"></label>'
            '<label>Password<input type="password" value="secret"></label>'
            '<button>Save</button><textarea aria-label="Notes">private document</textarea>'
            '<button style="display:none">Hidden</button>'
        )
        state = b.observe()
        serialized = str(state)
        assert "Project" in serialized and "Save" in serialized and "Notes" in serialized
        assert all(
            text not in serialized
            for text in ("private text", "Password", "secret", "private document", "Hidden")
        )
        b.page.set_content("<button>Same</button><button>Same</button>")
        candidate = b.candidates("browser_click", "Same")[0]
        b.page.locator("button").first.evaluate("e => e.replaceWith(e.cloneNode(true))")
        from flowpilot.models import StaleBinding

        with pytest.raises(StaleBinding, match="element changed"):
            b.validate(candidate)
        b.page.set_content(
            "<button onclick=\"document.getElementById('clock').textContent='tick'\">Timer</button><p id=\"clock\"></p>"
        )
        candidate = b.candidates("browser_click", "Timer")[0]
        assert not b.execute("browser_click", candidate).verified
    finally:
        b.close()
        server.shutdown()
        server.server_close()


@pytest.mark.browser
def test_dead_context_relaunches_instead_of_failing_forever(tmp_path):
    from flowpilot.browser import BrowserTools

    browser = BrowserTools(tmp_path, headless=True)
    try:
        browser.start()
        first = browser.context
        assert browser._alive()
        # Simulate the real-world death: Chrome exits (crash, user close, or the
        # profile lock lost to another instance) while the object stays cached.
        browser.context.close()
        assert not browser._alive()
        browser.start()
        assert browser._alive()
        assert browser.context is not first
        browser.page.set_content("<button>Alive</button>")
        assert browser.page.locator("button").count() == 1
    finally:
        browser.close()
