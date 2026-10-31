"""Owned headless HTTP/DOM fixtures; never attach to a personal browser."""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from flowpilot.browser import BrowserTools
from flowpilot.models import AutomationError, Cancelled


@pytest.fixture(scope="module")
def fixture_url():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(404 if self.path == "/missing" else 200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<title>Owned browser fixture</title><button>Initial</button>")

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
def browser(tmp_path, fixture_url):
    tool = BrowserTools(tmp_path, headless=True)
    try:
        assert tool.navigate(fixture_url).verified
        yield tool
    finally:
        tool.close()


def test_candidates_accumulate_across_labels_in_one_generation(browser):
    browser.page.set_content("<button>First</button><button>Second</button>")
    browser.begin_candidates()
    first = browser.candidates("browser_click", "First", reset=False)[0]
    second = browser.candidates("browser_click", "Second", reset=False)[0]
    assert first["element"] != second["element"]
    assert browser.validate(first).inner_text() == "First"
    assert browser.validate(second).inner_text() == "Second"


def test_new_generation_rejects_old_candidate_even_when_element_id_reused(browser):
    browser.page.set_content("<button>Same</button>")
    old = browser.candidates("browser_click", "Same")[0]
    current = browser.candidates("browser_click", "Same")[0]
    assert old["element"] == current["element"]
    with pytest.raises(AutomationError, match="changed|generation"):
        browser.validate(old)
    assert browser.validate(current).inner_text() == "Same"


def test_same_url_tab_substitution_invalidates_selected_element(browser, fixture_url):
    browser.page.set_content("<button>Same</button>")
    old = browser.candidates("browser_click", "Same")[0]
    browser.page = browser.context.new_page()
    browser.page.goto(fixture_url)
    browser.page.set_content("<button>Same</button>")
    with pytest.raises(AutomationError, match="page changed|context|binding"):
        browser.validate(old)


def test_hidden_irrelevant_nodes_do_not_consume_observation_bound(browser):
    browser.page.set_content(
        "<div role='presentation'></div>" * 300
        + "<button style='display:none'>Hidden</button>" * 300
        + "<button role='tab' aria-selected='true'>Details</button>"
        + "<button role='menuitem' aria-expanded='false'>Options</button>"
        + "<a href='/next'>Next</a>"
        + "<input aria-label='Secret' type='password' value='do-not-echo'>"
        + "<textarea aria-label='Notes'>private body</textarea>"
    )
    state = browser.observe()
    by_name = {control["name"]: control for control in state["controls"]}
    assert by_name["Details"]["selected"] is True
    assert by_name["Options"]["expanded"] is False
    assert by_name["Next"]["href"].endswith("/next")
    assert state["mode"] == "managed" and state["context_id"] and state["page_id"]
    assert "private body" not in str(state) and "do-not-echo" not in str(state)
    assert "Secret" not in by_name and "Hidden" not in by_name


@pytest.mark.parametrize("html,label", [
    ("<button role='tab' aria-selected='false' onclick=\"this.setAttribute('aria-selected','true')\">Details</button>", "Details"),
    ("<label>Choice<input type='radio' name='choice'></label>", "Choice"),
    ("<div role='menuitem' aria-expanded='false' onclick=\"this.setAttribute('aria-expanded','true')\">Options</div>", "Options"),
    ("<button role='combobox' aria-label='Country' aria-expanded='false' onclick=\"this.setAttribute('aria-expanded','true')\">Country</button>", "Country"),
])
def test_supported_dom_choices_bind_and_verify_actual_state_change(browser, html, label):
    browser.page.set_content(html)
    choice = browser.candidates("browser_click", label)[0]
    assert browser.execute("browser_click", choice).verified


def test_placeholder_observed_textbox_is_fillable_by_the_same_name(browser):
    browser.page.set_content("<input placeholder='Project'>")
    assert browser.observe()["controls"][0]["name"] == "Project"
    candidate = browser.candidates("browser_fill", "Project")[0]
    assert browser.execute("browser_fill", {**candidate, "text": "fixture"}).verified
    assert browser.page.locator("input").input_value() == "fixture"


def test_candidate_signatures_do_not_echo_private_textarea_body(browser):
    browser.page.set_content("<textarea aria-label='Notes'>private document</textarea>")
    candidate = browser.candidates("browser_fill", "Notes")[0]
    assert "private document" not in str(candidate)
    assert browser.validate(candidate).input_value() == "private document"


def test_cancelled_navigation_does_not_start_browser(tmp_path):
    tool = BrowserTools(tmp_path, headless=True)
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(Cancelled):
        tool.navigate("https://example.test", cancel)
    assert tool.page is None


def test_cancelled_fill_never_changes_dom(browser):
    browser.page.set_content("<input aria-label='Project' value='original'>")
    candidate = browser.candidates("browser_fill", "Project")[0]
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(Cancelled):
        browser.execute("browser_fill", {**candidate, "text": "replacement"}, cancel)
    assert browser.page.locator("input").input_value() == "original"


def test_cancellation_after_validation_prevents_click(browser, monkeypatch):
    browser.page.set_content("<button onclick=\"this.textContent='Changed'\">Original</button>")
    candidate = browser.candidates("browser_click", "Original")[0]
    cancel = threading.Event()
    actual_validate = browser.validate

    def validate(args):
        element = actual_validate(args)
        cancel.set()
        return element

    monkeypatch.setattr(browser, "validate", validate)
    with pytest.raises(Cancelled):
        browser.execute("browser_click", candidate, cancel)
    assert browser.page.locator("button").inner_text() == "Original"


def test_click_navigation_to_http_error_is_not_verified(browser, fixture_url):
    browser.page.set_content(f"<a href='{fixture_url}/missing'>Missing</a>")
    candidate = browser.candidates("browser_click", "Missing")[0]
    assert not browser.execute("browser_click", candidate).verified


def test_new_tab_http_error_is_not_verified(browser, fixture_url):
    browser.page.set_content(f"<a href='{fixture_url}/missing' target='_blank'>Missing tab</a>")
    candidate = browser.candidates("browser_click", "Missing tab")[0]
    assert not browser.execute("browser_click", candidate).verified


def test_new_tab_unsafe_scheme_is_not_verified(browser):
    browser.page.set_content("<a href='data:text/html,unsafe' target='_blank'>Unsafe tab</a>")
    candidate = browser.candidates("browser_click", "Unsafe tab")[0]
    with pytest.raises(AutomationError, match="HTTP|unsafe|URL"):
        browser.execute("browser_click", candidate)
    assert len(browser.context.pages) == 1


def test_click_dialog_is_dismissed_without_acceptance(browser):
    browser.page.set_content(
        "<button onclick=\"this.textContent=confirm('approve fixture?')?'Accepted':'Dismissed'\">Prompt</button>"
    )
    candidate = browser.candidates("browser_click", "Prompt")[0]
    browser.execute("browser_click", candidate)
    assert browser.page.locator("button").inner_text() == "Dismissed"


def test_fill_rejects_page_substitution_during_input(browser, fixture_url, monkeypatch):
    browser.page.set_content("<input aria-label='Project'>")
    candidate = browser.candidates("browser_fill", "Project")[0]
    element = browser.validate(candidate)
    actual_fill = element.fill
    replacement = browser.context.new_page()
    replacement.goto(fixture_url)

    def fill(text):
        actual_fill(text)
        browser.page = replacement

    monkeypatch.setattr(element, "fill", fill)
    with pytest.raises(AutomationError, match="page changed"):
        browser.execute("browser_fill", {**candidate, "text": "fixture"})


def test_click_cannot_verify_state_change_on_existing_http_error(browser, fixture_url):
    assert not browser.navigate(fixture_url + "/missing").verified
    browser.page.set_content("<button onclick=\"this.textContent='Changed'\">Original</button>")
    candidate = browser.candidates("browser_click", "Original")[0]
    assert not browser.execute("browser_click", candidate).verified


def test_successful_new_tab_switches_managed_page_identity(browser, fixture_url):
    old_page = browser.page
    browser.page.set_content(f"<a href='{fixture_url}/next' target='_blank'>Next tab</a>")
    old_metadata = browser.observe()
    candidate = browser.candidates("browser_click", "Next tab")[0]
    assert browser.execute("browser_click", candidate).verified
    state = browser.observe()
    assert browser.page is not old_page and state["url"].endswith("/next")
    assert state["context_id"] == old_metadata["context_id"]
    assert state["page_id"] != old_metadata["page_id"]
    with pytest.raises(AutomationError, match="page changed"):
        browser.validate(candidate)


def test_same_element_label_and_placeholder_queries_do_not_duplicate_candidates(browser):
    browser.page.set_content("<input aria-label='Project' placeholder='Project'>")
    browser.begin_candidates()
    initial = browser.candidates("browser_fill", "Project", reset=False)
    repeated = browser.candidates("browser_fill", "Project", reset=False)
    assert len(initial) == len(repeated) == 1
    assert initial[0]["element"] == repeated[0]["element"]
    assert browser.validate(initial[0]).is_editable()


def test_cancellation_after_click_stops_polling_without_replaying(browser, monkeypatch):
    browser.page.set_content("<button onclick=\"this.textContent='Changed'\">Original</button>")
    candidate = browser.candidates("browser_click", "Original")[0]
    element = browser.validate(candidate)
    actual_click = element.click
    cancel = threading.Event()
    dispatches = []

    def click(**kwargs):
        dispatches.append(True)
        actual_click(**kwargs)
        cancel.set()

    monkeypatch.setattr(element, "click", click)
    with pytest.raises(Cancelled):
        browser.execute("browser_click", candidate, cancel)
    assert dispatches == [True] and browser.page.locator("button").inner_text() == "Changed"


def test_reloaded_same_url_document_normalizes_stale_element_error(browser, fixture_url):
    browser.page.set_content("<button>Initial</button>")
    candidate = browser.candidates("browser_click", "Initial")[0]
    browser.page.goto(fixture_url)
    with pytest.raises(AutomationError, match="element changed"):
        browser.validate(candidate)


def test_cancel_after_navigation_dispatch_is_not_retried(browser, fixture_url, monkeypatch):
    actual_goto = browser.page.goto
    cancel = threading.Event()
    dispatches = []

    def goto(url, **kwargs):
        dispatches.append(url)
        response = actual_goto(url, **kwargs)
        cancel.set()
        return response

    monkeypatch.setattr(browser.page, "goto", goto)
    with pytest.raises(Cancelled):
        browser.navigate(fixture_url + "/next", cancel)
    assert dispatches == [fixture_url + "/next"]


def test_navigation_poll_checks_cancellation(browser, fixture_url, monkeypatch):
    cancel = threading.Event()
    actual_wait = browser.page.wait_for_load_state

    def wait_for_load_state(*args, **kwargs):
        cancel.set()
        return actual_wait(*args, **kwargs)

    monkeypatch.setattr(browser.page, "wait_for_load_state", wait_for_load_state)
    with pytest.raises(Cancelled):
        browser.navigate(fixture_url + "/next", cancel)


def test_page_binding_survives_element_generations_but_not_same_url_tab_substitution(browser, fixture_url):
    binding = browser.page_binding()
    browser.begin_candidates()
    browser.begin_candidates()
    assert browser.validate_page(binding) is browser.page
    browser.page = browser.context.new_page()
    browser.page.goto(fixture_url)
    with pytest.raises(AutomationError, match="page changed|binding"):
        browser.validate_page(binding)


def test_link_candidates_sanitize_public_urls_and_keep_exact_private_href(browser, fixture_url):
    browser.navigate(fixture_url + "/?private=page-secret#section")
    browser.page.set_content("<a href='/next?private=link-secret#target'>Next</a>")
    link = browser.link_candidates()[0]
    assert link["label"] == link["name"] == "Next"
    assert link["href"] == fixture_url + "/next"
    assert link["url"] == fixture_url + "/"
    assert link["_href"] == fixture_url + "/next?private=link-secret#target"
    assert browser.validate_link(link) == link["_href"]
    assert link["mode"] == "managed" and link["signature"] and link["generation"]


def test_link_binding_rejects_href_change_even_when_public_url_is_unchanged(browser):
    browser.page.set_content("<a href='/next?token=first'>Next</a>")
    link = browser.link_candidates()[0]
    browser.page.locator("a").evaluate("e => e.href='/next?token=second'")
    with pytest.raises(AutomationError, match="changed"):
        browser.validate_link(link)


def test_link_binding_rejects_same_url_wrong_page(browser, fixture_url):
    browser.page.set_content("<a href='/next'>Next</a>")
    link = browser.link_candidates()[0]
    browser.page = browser.context.new_page()
    browser.page.goto(fixture_url)
    browser.page.set_content("<a href='/next'>Next</a>")
    with pytest.raises(AutomationError, match="page changed|binding"):
        browser.validate_link(link)


def test_link_discovery_excludes_hidden_javascript_and_action_controls(browser):
    browser.page.set_content(
        "<a href='/visible'>Visible</a>"
        "<a href='/hidden' style='display:none'>Hidden</a>"
        "<a href='javascript:alert(1)'>Script</a>"
        "<a href='https://user:password@example.test/'>Credentials</a>"
        "<button onclick=\"location.href='/button'\">Button</button>"
        "<a role='button' href='/submit'>Submit</a>"
        "<form><button type='submit'>Account submission</button></form>"
        "<a download href='/file'>Download</a>"
    )
    assert [link["name"] for link in browser.link_candidates()] == ["Visible"]


def test_link_queries_accumulate_multiple_stable_bindings_and_rank_relevance(browser):
    browser.page.set_content("<a href='/news'>News</a><a href='/research'>Research papers</a>")
    browser.begin_candidates()
    research = browser.link_candidates("research")[0]
    news = browser.link_candidates("news")[0]
    assert research["name"] == "Research papers" and news["name"] == "News"
    assert research["element"] != news["element"]
    assert browser.validate_link(research).endswith("/research")
    assert browser.validate_link(news).endswith("/news")


def test_link_query_ranking_precedes_candidate_bound(browser):
    browser.page.set_content(
        "".join(f"<a href='/unrelated/{i}'>Unrelated {i}</a>" for i in range(80))
        + "<a href='/research'>Research</a>"
    )
    candidates = browser.link_candidates("research")
    assert candidates[0]["name"] == "Research" and len(candidates) <= 40


def test_goal_relevance_precedes_visible_interactive_observation_bound(browser):
    browser.page.set_content("".join(f"<button>Unrelated {i}</button>" for i in range(100))
                             + "<button role='tab' aria-selected='false'>Research</button>")
    state = browser.observe(query="Choose Research")
    assert state["controls"][0]["name"] == "Research" and len(state["controls"]) <= 80


def test_blank_managed_page_can_bind_navigation_without_allowing_dom_actions(browser, fixture_url):
    browser.page = browser.context.new_page()
    binding = browser.page_binding()
    assert binding["url"] == "about:blank" and browser.validate_page(binding) is browser.page
    with pytest.raises(AutomationError):
        browser.candidates("browser_click", "Anything")
    assert browser.navigate(fixture_url).verified


def test_unmatched_managed_link_query_does_not_select_an_unrelated_single_link(browser):
    browser.page.set_content("<a href='/product/help'>Product help</a>")
    assert browser.link_candidates("CompletelyMissingXYZ") == []


def test_managed_plain_typing_uses_focused_dom_field_and_never_native_window(browser, monkeypatch):
    from test_backend_capability_routes import routing_backend

    from flowpilot.models import Intent, Observation

    backend, _ = routing_backend(monkeypatch)
    backend.browser = browser
    backend._active_browser = ("managed", 0)
    backend.native.observe = lambda **kwargs: pytest.fail("Selected managed input cannot fall through to native desktop")
    browser.page.set_content('<input aria-label="Query"><input aria-label="Other">')
    browser.page.get_by_label("Query").focus()
    step = Intent("type_text", {"text": "owned Unicode \u03a9"})
    observation = backend.observe_for(step)
    assert isinstance(observation, Observation) and observation.browser["mode"] == "managed"
    action = backend.candidates(step, observation)[0]
    assert action.kind == "browser_fill" and backend.direct_action(step, [action]) == action
    backend.validate(action)
    assert backend.execute(action, threading.Event()).verified
    assert browser.page.get_by_label("Query").input_value() == step.args["text"]
    assert browser.page.get_by_label("Other").input_value() == ""


def test_managed_unfocused_or_password_typing_never_guesses_another_field(browser):
    browser.page.set_content('<input aria-label="Query"><input type="password" aria-label="Password">')
    with pytest.raises(AutomationError, match="focused|editable"):
        browser.focused_candidates()
    browser.page.get_by_label("Password").focus()
    with pytest.raises(AutomationError, match="focused|password|editable"):
        browser.focused_candidates()


def test_contenteditable_has_a_readable_exact_receipt(browser):
    browser.page.set_content('<div contenteditable="true" role="textbox" aria-label="Editor"></div>')
    action = browser.candidates("browser_fill", "Editor")[0]
    assert browser.execute("browser_fill", {**action, "text": "owned \u03a9\nsecond line"}).verified
