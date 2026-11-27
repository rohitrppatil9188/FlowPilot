"""A managed browser, isolated from the user's normal Chrome/Edge profile."""

import hashlib
import re
import time
from urllib.parse import urlparse

from .models import AutomationError, Cancelled, Result, StaleBinding
from .perception import relevant_first


def validate_url(url):
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname or p.username or p.password:
        raise AutomationError("Only HTTP(S) URLs without embedded credentials are supported.")
    return url


class BrowserTools:
    def __init__(self, runtime, headless=False, *, channel=None, profile_name="browser-profile"):
        self.runtime, self.headless = runtime, headless
        self.channel, self.profile_name = channel, profile_name
        self.playwright = self.context = self.page = None
        self._elements, self._bindings = {}, {}
        self._generation = 0
        self._candidate_page = None
        self._navigation_statuses, self._pending_statuses = {}, {}
        self._page_bindings = {}
        self._page_sequence = 0

    def _reset(self):
        # A context that died (browser closed, crash, or lost profile lock to
        # another instance) must not poison every future browser command.
        context, playwright = self.context, self.playwright
        self.playwright = self.context = self.page = None
        self._elements, self._bindings = {}, {}
        self._generation = 0
        self._candidate_page = None
        self._navigation_statuses, self._pending_statuses = {}, {}
        self._page_bindings = {}
        self._page_sequence = 0
        for closer in (getattr(context, "close", None), getattr(playwright, "stop", None)):
            if callable(closer):
                try:
                    closer()
                except Exception:
                    pass

    def _alive(self):
        if not self.context:
            return False
        try:
            return bool(self.context.pages) and any(not page.is_closed() for page in self.context.pages)
        except Exception:
            return False

    def start(self):
        if self._alive():
            return
        if self.context or self.playwright:
            self._reset()
        from playwright.sync_api import sync_playwright

        self.playwright = sync_playwright().start()
        requested_channel = self.channel
        channels = [requested_channel]
        if requested_channel == "chrome":
            channels.extend(["msedge", None])
        elif requested_channel:
            channels.append(None)
        last_error = None
        last_missing = False
        for candidate in channels:
            profile_dir = (
                self.profile_name
                if candidate == requested_channel
                else f"{self.profile_name}-{candidate or 'chromium'}"
            )
            context = None
            try:
                launch_kwargs = {
                    "headless": self.headless,
                    "accept_downloads": False,
                }
                if self.headless:
                    launch_kwargs["viewport"] = {"width": 1200, "height": 800}
                else:
                    launch_kwargs["args"] = ["--start-maximized"]
                    launch_kwargs["no_viewport"] = True
                context = self.playwright.chromium.launch_persistent_context(
                    str(self.runtime / profile_dir),
                    **({"channel": candidate} if candidate else {}),
                    **launch_kwargs,
                )
                context.set_default_timeout(5000)
                context.on("response", self._record_navigation_response)
                page = context.pages[0] if context.pages else context.new_page()
                self.context = context
                self.page = page
                self.channel = candidate
                return
            except Exception as exc:
                if context is not None:
                    try:
                        context.close()
                    except Exception:
                        pass
                last_error = exc
                message = str(exc).lower()
                # Only fall back to another installed/bundled browser when the requested
                # channel is genuinely missing; never bypass a profile lock or crash loop.
                last_missing = any(
                    token in message
                    for token in (
                        "not found",
                        "does not exist",
                        "doesn't exist",
                        "not installed",
                        "distribution",
                        "cannot find",
                    )
                )
                if not last_missing:
                    break
        self.playwright.stop()
        self.playwright = None
        raise AutomationError(
            "Google Chrome could not start with FlowPilot's dedicated profile. Close another FlowPilot browser instance."
            if requested_channel == "chrome" and not last_missing else
            "Managed browser launch failed. Run: python -m playwright install chromium"
        ) from last_error

    @staticmethod
    def _cancel(cancel):
        if cancel is not None and cancel.is_set():
            raise Cancelled("Cancelled during managed browser operation; dispatched input is not replayed.")

    def _metadata(self):
        return {"mode": "managed", "context_id": str(id(self.context)), "page_id": str(id(self.page))}

    @staticmethod
    def _public_url(url):
        validate_url(url)
        return urlparse(url)._replace(query="", fragment="").geturl()

    def page_binding(self):
        if not self.page or self.page.is_closed():
            raise AutomationError("Open a managed browser page first with Go to https://…")
        public_url = "about:blank" if self.page.url == "about:blank" else self._public_url(self.page.url)
        record = self.context, self.page, self.page.url
        token = next((key for key, current in self._page_bindings.items()
                      if current[0] is self.context and current[1] is self.page
                      and current[2] == self.page.url), None)
        if token is None:
            self._page_sequence += 1
            token = f"page-{self._page_sequence}"
            self._page_bindings[token] = record
            if len(self._page_bindings) > 128:
                del self._page_bindings[next(iter(self._page_bindings))]
        return {**self._metadata(), "url": public_url, "_url": self.page.url, "_page_binding": token}

    def validate_page(self, binding):
        record = self._page_bindings.get(binding.get("_page_binding"))
        if (not self.page or self.page.is_closed() or record is None
                or record[0] is not self.context or record[1] is not self.page
                or record[2] != self.page.url or binding.get("_url") != record[2]
                or any(binding.get(key) != value for key, value in self._metadata().items())
                or binding.get("url") != ("about:blank" if self.page.url == "about:blank" else self._public_url(self.page.url))):
            raise AutomationError("Browser page changed after navigation selection; submit the command again.")
        if self.page.url != "about:blank":
            validate_url(self.page.url)
        return self.page

    def _record_navigation_response(self, response):
        if not response.request.is_navigation_request():
            return
        try:
            frame = response.frame
        except Exception:
            # A popup may start loading before Chromium creates its Frame.
            self._pending_statuses[response.url] = response.status
            return
        if frame == frame.page.main_frame:
            self._navigation_statuses[frame.page] = response.status

    def _status(self, page):
        return self._navigation_statuses.get(page, self._pending_statuses.get(page.url))

    def _wait_document(self, page, cancel):
        from playwright.sync_api import TimeoutError

        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            self._cancel(cancel)
            if page.is_closed():
                raise AutomationError("Managed browser page closed during navigation.")
            validate_url(page.url)
            try:
                page.wait_for_load_state("domcontentloaded", timeout=100)
                self._cancel(cancel)
                validate_url(page.url)
                return
            except TimeoutError:
                continue
        raise AutomationError("Managed browser navigation did not finish; no input replay attempted.")

    @staticmethod
    def _page_result(page, detail, status=None):
        if page.is_closed():
            raise AutomationError("Managed browser page closed before verification.")
        validate_url(page.url)
        validate_url(page.evaluate("() => document.documentURI"))
        if status is not None and status >= 400:
            return Result(False, f"Browser returned HTTP {status}")
        return Result(True, detail)

    def navigate(self, url, cancel=None):
        self._cancel(cancel)
        validate_url(url)
        self.start()
        self._cancel(cancel)
        page = self.page
        def dismiss(dialog):
            dialog.dismiss()
        page.on("dialog", dismiss)
        try:
            self._cancel(cancel)
            response = page.goto(url, wait_until="commit", timeout=20000)
            self._cancel(cancel)
            self._wait_document(page, cancel)
            if self.page is not page:
                raise AutomationError("Browser page changed during navigation.")
            return self._page_result(page, "Loaded browser page: " + page.url,
                                     response.status if response else None)
        except (AutomationError, Cancelled):
            raise
        except Exception as exc:
            self._cancel(cancel)
            raise AutomationError("Managed browser navigation failed; no retry attempted.") from exc
        finally:
            page.remove_listener("dialog", dismiss)

    def observe(self, query=""):
        if not self.page or self.page.is_closed():
            raise AutomationError("Open a managed browser page first with Go to https://…")
        validate_url(self.page.url)
        # Visible interactive labels only. Values, document bodies and passwords
        # never enter selection context; DOM bindings remain local.
        state = self.page.evaluate("""() => {
            const controls = [];
            const nodes = document.querySelectorAll('input,textarea,select,button,a,[role]');
            for (const e of nodes) {
                const type = String(e.type || '').toLowerCase();
                if (type === 'password' || type === 'hidden' || !e.getClientRects().length ||
                    getComputedStyle(e).visibility === 'hidden') continue;
                const tag = e.tagName.toLowerCase();
                const role = e.getAttribute('role') || ({input: type === 'checkbox' ? 'checkbox' :
                    type === 'radio' ? 'radio' : 'textbox', textarea:'textbox', select:'combobox',
                    button:'button', a:'link'})[tag];
                if (!['textbox','button','link','checkbox','radio','combobox','tab','menuitem'].includes(role)) continue;
                const labelled = (e.getAttribute('aria-labelledby') || '').split(/\\s+/)
                    .map(id => document.getElementById(id)?.textContent || '').join(' ');
                const labels = e.labels ? Array.from(e.labels).map(l => l.textContent).join(' ') : '';
                const name = e.getAttribute('aria-label') || labelled.trim() || labels ||
                    (['button','link','tab','menuitem','checkbox','radio'].includes(role) ? e.textContent : '') || e.getAttribute('placeholder') || '';
                if (!name.trim()) continue;
                const control = {role, name:name.trim(), enabled:!e.disabled &&
                    e.getAttribute('aria-disabled') !== 'true'};
                for (const key of ['selected','expanded','pressed','checked']) {
                    const value = e.getAttribute('aria-' + key);
                    if (value === 'true' || value === 'false') control[key] = value === 'true';
                }
                if (type === 'checkbox' || type === 'radio') control.checked = !!e.checked;
                if (role === 'link' && e.href) {
                    try {
                        const href = new URL(e.href, location.href);
                        if (['http:','https:'].includes(href.protocol) && !href.username && !href.password) {
                            href.search = ''; href.hash = ''; control.href = href.href;
                        }
                    } catch {}
                }
                controls.push(control);
            }
            return {url:location.href, title:document.title, controls};
        }""")
        count = len(state["controls"])
        state["controls"] = relevant_first(state["controls"], query)
        return {**state, **self._metadata(), "observed_controls": count}

    def begin_candidates(self):
        if not self.page or self.page.is_closed():
            raise AutomationError("Open a managed browser page first with Go to https://…")
        validate_url(self.page.url)
        for element in self._elements.values():
            try:
                element.dispose()
            except Exception:
                pass  # The old document/context may already have been destroyed.
        self._elements, self._bindings = {}, {}
        self._generation += 1
        self._candidate_page = self.page

    def candidates(self, kind, label, reset=True):
        if reset or self._candidate_page is None:
            self.begin_candidates()
        if not self.page or self.page.is_closed() or self.page is not self._candidate_page:
            raise AutomationError("Browser page changed during candidate discovery.")
        if kind not in ("browser_fill", "browser_click"):
            raise AutomationError("Unsupported managed browser candidate kind.")
        result = []
        queries = (
            [self.page.get_by_label(label, exact=True), self.page.get_by_placeholder(label, exact=True)]
            if kind == "browser_fill"
            else [
                self.page.get_by_role("button", name=label, exact=True),
                self.page.get_by_role("link", name=label, exact=True),
                self.page.get_by_role("checkbox", name=label, exact=True),
                self.page.get_by_role("radio", name=label, exact=True),
                self.page.get_by_role("tab", name=label, exact=True),
                self.page.get_by_role("menuitem", name=label, exact=True),
                self.page.get_by_role("combobox", name=label, exact=True),
            ]
        )
        for query in queries:
            for i in range(min(query.count(), 8)):
                el = query.nth(i).element_handle()
                if el is None:
                    continue
                if not el.is_visible() or not el.is_enabled():
                    el.dispose()
                    continue
                if self._is_password(el) or kind == "browser_fill" and not el.is_editable():
                    el.dispose()
                    continue
                args = self._bind_element(el, label)
                if not any(item["element"] == args["element"] for item in result):
                    result.append(args)
        return result

    def focused_candidates(self):
        self.begin_candidates()
        element = self.page.evaluate_handle("() => document.activeElement").as_element()
        fillable = element is not None and element.evaluate("e => e.isContentEditable || ['INPUT','TEXTAREA'].includes(e.tagName) && !['checkbox','radio','button','submit','reset','file','hidden'].includes(String(e.type).toLowerCase())")
        if not fillable or not element.is_visible() or not element.is_enabled() or self._is_password(element) or not element.is_editable():
            if element is not None:
                element.dispose()
            raise AutomationError("Managed browser has no safe focused editable field; select its field explicitly.")
        label = element.get_attribute("aria-label") or element.get_attribute("placeholder") or "Focused editable field"
        return [{**self._bind_element(element, label), "_focused": True}]

    def _bind_element(self, el, label):
        try:
            duplicate = next((index for index, other in self._elements.items()
                              if el.evaluate("(e, other) => e === other", other)), None)
        except Exception as exc:
            el.dispose()
            raise AutomationError("Browser page changed during candidate discovery.") from exc
        if duplicate is not None:
            el.dispose()
            return dict(self._bindings[duplicate][2])
        index = len(self._elements)
        args = {"element": index, "label": label, "url": self.page.url, "signature": self._signature(el),
                "generation": self._generation, **self._metadata()}
        self._elements[index] = el
        self._bindings[index] = self.page, self._generation, args
        return dict(args)

    def link_candidates(self, query=""):
        if self._candidate_page is None:
            self.begin_candidates()
        if not self.page or self.page.is_closed() or self.page is not self._candidate_page:
            raise AutomationError("Browser page changed during link discovery.")
        page_binding = self.page_binding()
        # Extract/rank metadata before bounding results, so irrelevant early
        # anchors cannot hide useful links. Handles remain local and exact.
        links = self.page.locator("a[href]").evaluate_all("""nodes => nodes.flatMap((e, index) => {
            if (!e.getClientRects().length || getComputedStyle(e).visibility === 'hidden' ||
                e.getAttribute('aria-disabled') === 'true' || e.hasAttribute('download') ||
                (e.getAttribute('role') && e.getAttribute('role') !== 'link')) return [];
            let href;
            try { href = new URL(e.href, location.href); } catch { return []; }
            if (!['http:','https:'].includes(href.protocol) || href.username || href.password) return [];
            const labelled = (e.getAttribute('aria-labelledby') || '').split(/\\s+/)
                .map(id => document.getElementById(id)?.textContent || '').join(' ');
            const name = (e.getAttribute('aria-label') || labelled.trim() || e.textContent ||
                e.querySelector('img')?.alt || e.getAttribute('title') || '').trim();
            if (!name) return [];
            return [{index, name, href:href.href}];
        })""")
        tokens = set(re.findall(r"\w+", str(query).casefold()))

        def relevance(link):
            name = link["name"].casefold()
            words = set(re.findall(r"\w+", name + " " + urlparse(link["href"]).path.casefold()))
            return (name != str(query).casefold(), -len(tokens & words), link["index"])

        result = []
        for link in sorted(links, key=relevance)[:40]:
            score = -relevance(link)[1]
            if tokens and not score:
                continue
            el = self.page.locator("a[href]").nth(link["index"]).element_handle()
            if el is None:
                continue
            if not el.is_visible() or not el.is_enabled():
                el.dispose()
                continue
            href = el.evaluate("e => e.href")
            if href != link["href"]:
                el.dispose()
                raise AutomationError("Browser link changed during discovery; submit the command again.")
            validate_url(href)
            args = self._bind_element(el, link["name"])
            result.append({**args, **page_binding, "label": link["name"], "name": link["name"],
                           "href": self._public_url(href), "_href": href, "role": "link", "_ambiguous": bool(tokens and score < len(tokens))})
        self.validate_page(page_binding)
        return result

    def validate_link(self, binding):
        self.validate_page(binding)
        el = self.validate(binding)
        try:
            href = el.evaluate("e => e.tagName === 'A' && e.hasAttribute('href') ? e.href : ''")
            if href != binding.get("_href") or self._public_url(href) != binding.get("href"):
                raise AutomationError("Browser link changed after selection; submit the command again.")
        except AutomationError:
            raise
        except Exception as exc:
            raise AutomationError("Browser link changed after selection; submit the command again.") from exc
        return href

    @staticmethod
    def _signature(el):
        snapshot = el.evaluate(
            "(e) => JSON.stringify({tag:e.tagName,id:e.id,type:e.type,name:e.name,href:e.href,"
            'role:e.getAttribute("role"),label:e.getAttribute("aria-label"),'
            'labelled:e.getAttribute("aria-labelledby"),placeholder:e.getAttribute("placeholder"),'
            'text:["INPUT","TEXTAREA","SELECT"].includes(e.tagName) || e.isContentEditable ? "" : e.textContent.slice(0,200)})'
        )
        return hashlib.sha256(snapshot.encode()).hexdigest()

    def validate(self, args):
        binding = self._bindings.get(args.get("element"))
        if (not self.page or self.page.is_closed() or self.page.url != args.get("_url", args.get("url"))
                or binding is None or binding[0] is not self.page
                or binding[1] != self._generation or args.get("generation") != self._generation
                or any(args.get(key) != value for key, value in self._metadata().items())):
            raise AutomationError("Browser page changed after selection; submit the command again.")
        validate_url(self.page.url)
        el = self._elements.get(args["element"])
        try:
            if (
                el is None
                or not el.evaluate("e => e.isConnected")
                or not el.is_visible()
                or not el.is_enabled()
                or self._signature(el) != args["signature"]
            ):
                raise StaleBinding("Browser element changed before dispatch; its fresh replacement is rebound once.")
            if self._is_password(el):
                raise AutomationError("Password fields are excluded from automation.")
        except AutomationError:
            raise
        except Exception as exc:
            raise StaleBinding("Browser element changed before dispatch; its fresh replacement is rebound once.") from exc
        if args.get("_focused") and not el.evaluate("e => e === document.activeElement"):
            raise AutomationError("Focused managed field changed after selection; no text entered.")
        return el

    @staticmethod
    def _is_password(el):
        return el.evaluate('(e) => String(e.type || "").toLowerCase() === "password"')

    def execute(self, kind, args, cancel=None):
        self._cancel(cancel)
        el = self.validate(args)
        self._cancel(cancel)
        page = self.page
        if kind == "browser_fill":
            el.fill(args["text"])
            self._cancel(cancel)
            if self.page is not page or page.url != args["url"]:
                raise AutomationError("Browser page changed during field input; no retry attempted.")
            result = self._page_result(page, "Browser field value verified", self._status(page))
            value = el.evaluate("e => e.isContentEditable ? e.innerText : e.value")
            return Result(result.verified and value == args["text"].replace("\r\n", "\n"), result.detail)
        if kind != "browser_click":
            raise AutomationError("Unsupported managed browser execution kind.")
        before_url = self.page.url
        before = self._signature(el)
        before_state = self._click_state(el)
        old_pages = set(self.context.pages)
        def dismiss(dialog):
            dialog.dismiss()
        dialog_pages = [page]

        def popup_dialogs(popup):
            popup.on("dialog", dismiss)
            dialog_pages.append(popup)

        # Dialogs are dismissed unless the user explicitly handles them. Never auto-accept purchases/delete prompts.
        page.on("dialog", dismiss)
        self.context.on("page", popup_dialogs)
        try:
            self._cancel(cancel)
            href = el.evaluate("e => e.tagName === 'A' ? e.href : ''")
            if href:
                validate_url(href)
            self._cancel(cancel)
            el.click(no_wait_after=True)
            for _ in range(10):
                self._cancel(cancel)
                if self.page is not page or page.is_closed():
                    raise AutomationError("Browser page changed during click verification.")
                page.wait_for_timeout(100)
                self._cancel(cancel)
                new_pages = set(self.context.pages) - old_pages
                if len(new_pages) > 1:
                    return Result(False, "Click opened multiple tabs; no tab selected automatically")
                if new_pages:
                    popup = next(iter(new_pages))
                    if popup.url == "about:blank":
                        continue
                    self._wait_document(popup, cancel)
                    result = self._page_result(popup, "Browser opened a new HTTP(S) tab",
                                               self._status(popup))
                    if result.verified:
                        self.page = popup
                    return result
                if page.url != before_url:
                    self._wait_document(page, cancel)
                    return self._page_result(page, "Browser URL changed after click", self._status(page))
                try:
                    changed = el.evaluate("e => e.isConnected") and (
                        self._signature(el) != before or self._click_state(el) != before_state
                    )
                except Exception as exc:
                    if "execution context was destroyed" in str(exc).lower():
                        continue
                    raise
                if changed:
                    self._cancel(cancel)
                    return self._page_result(page, "Clicked element state changed", self._status(page))
            return Result(False, "Click dispatched; no target-specific browser change could be verified")
        except (AutomationError, Cancelled):
            raise
        except Exception as exc:
            self._cancel(cancel)
            raise AutomationError("Managed browser click could not be verified; no retry attempted.") from exc
        finally:
            page.remove_listener("dialog", dismiss)
            for popup in dialog_pages[1:]:
                popup.remove_listener("dialog", dismiss)
            self.context.remove_listener("page", popup_dialogs)

    @staticmethod
    def _click_state(el):
        return el.evaluate(
            "e => JSON.stringify([e.checked,e.disabled,e.selectedIndex,e.getAttribute('aria-expanded'),"
            "e.getAttribute('aria-pressed'),e.getAttribute('aria-selected'),e.getAttribute('aria-checked')])"
        )

    def fingerprint(self):
        body = self.page.evaluate(
            "() => document.body ? document.body.innerText.slice(0,15000) + "
            'JSON.stringify(Array.from(document.querySelectorAll("input")).map(e=>'
            '[e.type,e.checked,e.type === "password" ? "" : e.value])) : ""'
        )
        return self.page.url, hashlib.sha256(body.encode()).hexdigest()

    def close(self):
        for element in self._elements.values():
            try:
                element.dispose()
            except Exception:
                pass
        self._elements, self._bindings = {}, {}
        self._candidate_page = None
        self._generation += 1
        self._navigation_statuses, self._pending_statuses = {}, {}
        self._page_bindings = {}
        if self.context:
            self.context.close()
        if self.playwright:
            self.playwright.stop()
        self.context = self.playwright = self.page = None
