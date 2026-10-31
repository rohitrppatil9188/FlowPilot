import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from flowpilot.browser_agent import BrowserStep, JevBrowserRunner, matches
from flowpilot.browser_page import BrowserPage
from flowpilot.models import AutomationError

pytestmark = pytest.mark.browser


@pytest.fixture(scope="module")
def site():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            pages = {"/": '<title>Owned browser lab</title><h1>Owned browser lab</h1><a href="/controls">Controls</a>',
                "/controls": '''<title>Controls</title><h1>Controls</h1><label>Search<input id="search"></label>
                <label>Colour<select id="colour"><option>Red</option><option>Blue</option></select></label>
                <button role="tab" aria-selected="false" onclick="this.setAttribute('aria-selected','true')">Appearance</button>
                <a href="/final">Finish</a><input type="password" aria-label="Secret" value="hidden-token">
                <textarea aria-label="Private document">do not export this body</textarea>''',
                "/lookup": '<title>Owned search</title><form action="/results"><label>Search<input name="q"></label></form>',
                "/results": '<title>Owned search results</title><h1>Results</h1><a href="/final">Finish</a>',
                "/final": '<title>Verified destination</title><h1>Verified destination</h1>'}
            self.wfile.write(pages.get(self.path.split("?")[0], pages["/"]).encode())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()
    worker.join(timeout=2)


@pytest.fixture
def page(tmp_path, site):
    browser = BrowserPage(tmp_path, headless=True, channel=None)
    try:
        browser.navigate(site + "/controls")
        yield browser
    finally:
        browser.release_snapshot()
        browser.close()


class OwnedSelector:
    def __init__(self):
        self.calls = []

    def select_browser(self, goal, step, state, actions, history, cancel):
        self.calls.append((step, state, actions))
        if step.kind == "submit" and not step.target:
            assert len(actions) == 1
            return actions[0]
        selected = next((a for a in actions if matches(step.target, a.args.get("label", ""))), None)
        assert selected, (step, [a.args.get("label") for a in actions])
        return selected


def test_long_dom_echo_is_redacted_before_public_metadata_is_clipped(page):
    import json

    from flowpilot.jev import redact_request
    from flowpilot.models import Action

    literal = "PRIVATE_DOM_ECHO_" * 40
    page.page.set_content(f"<title>{literal}</title><h1>{literal}</h1><button>{literal}</button>")
    state = page.scan(BrowserStep("click", "click", "PRIVATE_DOM_ECHO_"), threading.Event())
    state.pop("actions")
    private = Action("private", "wait", {"_goal_payloads": [literal]}, "Private")
    assert "PRIVATE_DOM_ECHO_" not in json.dumps(redact_request(state, [private]))


def test_single_prompt_drives_unfamiliar_http_controls_to_final_page(page, site):
    selector = OwnedSelector()
    result = JevBrowserRunner(page, selector).run(
        f'Open Chrome and go to {site} then click Controls and fill Search with "bread and butter" '
        'and select Blue from Colour and click Appearance and click Finish', threading.Event())
    assert result["status"] == "complete" and len(result["completed"]) == 7
    assert page.page.url == site + "/final" and len(selector.calls) == 5
    exported = str([(state, [a.description for a in actions]) for _, state, actions in selector.calls])
    assert "hidden-token" not in exported and "do not export this body" not in exported


def test_changed_original_node_does_not_rebind_to_same_label_replacement(page):
    step = BrowserStep("click Appearance", "click", "Appearance")
    state = page.scan(step, threading.Event())
    action = next(a for a in state["actions"] if a.args["label"] == "Appearance")
    page.page.get_by_role("tab").evaluate("e => e.outerHTML = '<button>Appearance</button>'")
    with pytest.raises(AutomationError):
        page.perform(action, step, threading.Event())
    assert page.page.get_by_role("button", name="Appearance").count() == 1


def test_changed_control_semantics_and_manual_draft_stop_before_input(page):
    step = BrowserStep("fill Search", "fill", "Search", "replacement")
    state = page.scan(step, threading.Event())
    action = state["actions"][0]
    page.page.locator("#search").fill("manual draft")
    with pytest.raises(AutomationError, match="draft preserved"):
        page.perform(action, step, threading.Event())
    assert page.page.locator("#search").input_value() == "manual draft"
    state = page.scan(step, threading.Event())
    page.page.locator("#search").evaluate("e => e.setAttribute('aria-label', 'Different field')")
    with pytest.raises(AutomationError, match="changed"):
        page.perform(state["actions"][0], step, threading.Event())


def test_no_effect_click_stops_without_duplicate_dispatch(page):
    page.page.evaluate("() => {window.calls=0;const b=document.createElement('button');b.textContent='No effect';b.onclick=()=>window.calls++;document.body.append(b)}")
    with pytest.raises(AutomationError, match="unverified"):
        JevBrowserRunner(page, OwnedSelector()).run("browser: click No effect and click Finish", threading.Event())
    assert page.page.evaluate("() => window.calls") == 1
    assert page.page.url.endswith("/controls")


def test_relevance_finds_late_shadow_root_controls_and_child_frames(page, site):
    page.page.evaluate("""() => {const host=document.createElement('div');document.body.append(host);
        host.attachShadow({mode:'open'}).innerHTML='<button aria-pressed="false" onclick="this.setAttribute(\"aria-pressed\",\"true\")">Quantum panel</button>';
        const f=document.createElement('iframe'); f.src='/controls'; document.body.append(f);}""")
    page.page.frame_locator("iframe").get_by_label("Search").wait_for()
    state = page.scan(BrowserStep("Quantum panel", "click", "Quantum panel"), threading.Event())
    assert state["actions"][0].args["label"] == "Quantum panel"
    assert any(c["name"] == "Search" for c in state["controls"])
    assert "do not export this body" not in str(state)


def test_current_website_search_uses_its_discovered_field_and_form_not_a_global_search_recipe(page, site):
    selector = OwnedSelector()
    result = JevBrowserRunner(page, selector, search_template=site + "/web?q={query}").run(
        f'Browser: go to {site}/lookup then search for "bread and butter" and click Finish', threading.Event())
    assert result["status"] == "complete" and page.page.url == site + "/final"
    assert [step.kind for step, _, _ in selector.calls] == ["fill", "click"]


def test_submit_preserves_a_draft_changed_after_flowpilot_filled_the_field(page, site):
    JevBrowserRunner(page, OwnedSelector()).run(f'Browser: go to {site}/lookup then fill Search with "draft"', threading.Event())
    page.page.get_by_label("Search").fill("manual correction")
    with pytest.raises(AutomationError, match="changed|draft"):
        JevBrowserRunner(page, OwnedSelector()).run("browser: press Enter", threading.Event())
    assert page.page.get_by_label("Search").input_value() == "manual correction"
