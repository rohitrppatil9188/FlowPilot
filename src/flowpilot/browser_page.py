"""Live DOM choices bound to original nodes in an owned Chrome context."""

import hashlib
import uuid

from .browser import BrowserTools, validate_url
from .browser_agent import matches, normalized
from .models import Action, AutomationError, Result

_SNAPSHOT = r"""() => {
    const nodes = [], controls = [], headings = [], values = [];
    let visited = 0;
    const visible = e => e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden'
        && !e.closest('[inert],[aria-hidden="true"]');
    const walk = root => {
        for (const e of root.querySelectorAll('*')) {
            if (++visited > 15000) return;
            if (e.shadowRoot) walk(e.shadowRoot);
            if (!visible(e)) continue;
            const tag = e.tagName.toLowerCase(), type = String(e.type || '').toLowerCase();
            if (/^h[1-6]$/.test(tag) || e.getAttribute('role') === 'heading') {
                if (headings.length < 30) headings.push((e.textContent || '').trim());
            }
            if (['password','hidden','file'].includes(type) || /password|one-time-code|cc-number|cc-csc/.test(e.autocomplete || '')) continue;
            let role = e.getAttribute('role') || ({a:'link',button:'button',textarea:'textbox',select:'combobox',
                input: ['checkbox','radio'].includes(type) ? type : ['submit','button','reset'].includes(type) ? 'button' : 'textbox'})[tag];
            if (e.isContentEditable) role = 'textbox';
            if (!['link','button','textbox','checkbox','radio','combobox','tab','menuitem','option','treeitem','switch'].includes(role)) continue;
            if (e.disabled || e.getAttribute('aria-disabled') === 'true') continue;
            const labelled = (e.getAttribute('aria-labelledby') || '').split(/\s+/).map(id =>
                e.getRootNode().getElementById?.(id)?.textContent || '').join(' ').trim();
            const labels = e.labels ? Array.from(e.labels).map(l=>{
                const copy=l.cloneNode(true);copy.querySelectorAll('input,textarea,select,button').forEach(n=>n.remove());
                return copy.textContent;}).join(' ').trim() : '';
            const name = (e.getAttribute('aria-label') || labelled || labels || e.getAttribute('placeholder') ||
                (role !== 'textbox' ? e.textContent || e.getAttribute('value') || e.querySelector('img')?.alt : '') ||
                e.getAttribute('title') || '').trim();
            if (!name || controls.length >= 1500) continue;
            let href = '';
            if (role === 'link' && e.href) {
                try { const u = new URL(e.href,location.href); if (!['https:','http:'].includes(u.protocol) || u.username || u.password) continue;
                    u.search = ''; u.hash = ''; href = u.href; } catch { continue; }
            }
            const c = {index:nodes.length,name,role,href,editable:role === 'textbox' && !e.readOnly,
                checked:e.checked === true || e.getAttribute('aria-checked') === 'true',
                selected:e.selected === true || e.getAttribute('aria-selected') === 'true',
                expanded:e.getAttribute('aria-expanded') === 'true'};
            c.signature = JSON.stringify({tag:e.tagName,id:e.id,type:e.type,name:e.name,href:e.href,
                role:e.getAttribute('role'),label:e.getAttribute('aria-label'),
                labelled:e.getAttribute('aria-labelledby'),placeholder:e.getAttribute('placeholder'),
                text:['INPUT','TEXTAREA','SELECT'].includes(e.tagName) || e.isContentEditable ? '' : e.textContent.slice(0,200)});
            if (tag === 'select') c.options = Array.from(e.options).filter(o=>!o.disabled).slice(0,100)
                .map(o=>({name:o.label,selected:o.selected}));
            nodes.push(e); controls.push(c); values.push(role === 'textbox' ? (e.isContentEditable ? e.innerText : e.value) : null);
        }
    };
    walk(document);
    return {nodes,controls,headings,values,title:document.title,url:location.href,truncated:visited>15000 || controls.length>=1500};
}"""


class BrowserPage(BrowserTools):
    def __init__(self, runtime, headless=False, *, channel="chrome"):
        super().__init__(runtime, headless, channel=channel, profile_name="chrome-profile" if channel == "chrome" else "browser-profile")
        self._snapshots, self._snapshot_id, self._scan_page, self._scan_url, self._tab_refs = [], "", None, "", {}
        self._last_field = None

    def release_snapshot(self):
        for snapshot in self._snapshots:
            try:
                snapshot.dispose()
            except Exception:
                pass
        self._snapshots = []
        self._snapshot_id = ""

    def scan(self, step, cancel):
        self._cancel(cancel)
        self.release_snapshot()
        if self.page is None or self.page.is_closed():
            raise AutomationError("Browser page is closed; open or navigate to a page first.")
        self._snapshot_id, self._scan_page, self._scan_url = uuid.uuid4().hex, self.page, self.page.url
        controls, headings, actions, self._tab_refs = [], [], [], {}
        # Fast path: navigation/tab/scroll/reload/submit steps never need a 15,000-node DOM snapshot walk.
        if step.kind in ("new_tab", "close_tab", "back", "forward", "reload", "scroll"):
            actions = [Action("b0", "browser_" + step.kind, {"_snapshot": self._snapshot_id,
                "_direction": step.value, "label": step.kind}, "Browser " + step.kind + " " + step.value)]
            return {"url": "about:blank" if self.page.url == "about:blank" else self._public_url(self.page.url),
                    "title": self.page.title(), "headings": [], "controls": [], "actions": actions}
        if step.kind == "submit":
            if self._last_field is not None and self._last_page is self.page and self._last_url == self.page.url:
                actions = [Action("b0", "browser_submit", {"_snapshot": self._snapshot_id, "label": self._last_label},
                    "Submit the previously filled " + self._last_label + " field with Enter")]
            return {"url": "about:blank" if self.page.url == "about:blank" else self._public_url(self.page.url),
                    "title": self.page.title(), "headings": [], "controls": [], "actions": actions}
        if step.kind == "switch_tab":
            for index, page in enumerate(self.context.pages):
                if page.is_closed() or page.url == "about:blank":
                    continue
                validate_url(page.url)
                self._tab_refs[index] = (page, page.url)
                title = page.title()
                actions.append(Action("", "browser_switch_tab", {"_snapshot": self._snapshot_id, "_tab": index,
                    "label": title, "url": self._public_url(page.url)}, "Switch to tab " + title))
            actions = [Action("b" + str(i), a.kind, a.args, a.description) for i, a in enumerate(actions[:48])]
            return {"url": "about:blank" if self.page.url == "about:blank" else self._public_url(self.page.url),
                    "title": self.page.title(), "headings": [], "controls": [], "actions": actions}
        self.begin_candidates() if self.page.url != "about:blank" else None
        for frame in self.page.frames[:12]:
            self._cancel(cancel)
            if frame.url != "about:blank":
                validate_url(frame.url)
            try:
                snapshot = frame.evaluate_handle(_SNAPSHOT)
                data = snapshot.evaluate("x => ({controls:x.controls,headings:x.headings,title:x.title,url:x.url,truncated:x.truncated})")
            except Exception as exc:
                raise AutomationError("Browser frame changed during observation; no input sent.") from exc
            frame_index = len(self._snapshots)
            self._snapshots.append(snapshot)
            headings.extend(data["headings"])
            controls.extend({**c, "_frame": frame_index} for c in data["controls"])
        tokens = set(normalized(step.target).split())
        controls.sort(key=lambda c: (not matches(step.target, c["name"]),
            -len(tokens & set(normalized(c["name"] + " " + c.get("href", "")).split()))))
        for c in controls:
            args = {"label": c["name"], "role": c["role"], "href": c.get("href", ""),
                    "_snapshot": self._snapshot_id, "_frame": c["_frame"], "_node": c["index"],
                    "_signature": hashlib.sha256(c["signature"].encode()).hexdigest()}
            if step.kind == "fill":
                if c["editable"]:
                    actions.append(Action("", "browser_fill", {**args, "text": step.value}, "Fill " + c["name"] + " with the supplied text"))
            elif step.kind == "select":
                for option in c.get("options", []):
                    if matches(step.value, option["name"]):
                        actions.append(Action("", "browser_select", {**args, "_option": option["name"]}, "Select " + option["name"] + " in " + c["name"]))
            elif step.kind in ("check", "uncheck"):
                if c["role"] in ("checkbox", "radio", "switch"):
                    actions.append(Action("", "browser_check", {**args, "_checked": step.kind == "check"}, step.kind.capitalize() + " " + c["name"]))
            elif step.kind in ("click", "visit") and c["role"] != "textbox":
                actions.append(Action("", "browser_click", args, "Use " + c["role"] + " " + c["name"]))
        actions = [Action("b" + str(i), a.kind, a.args, a.description) for i, a in enumerate(actions[:48])]
        return {"url": "about:blank" if self.page.url == "about:blank" else self._public_url(self.page.url),
                "title": self.page.title(), "headings": headings[:30],
                "controls": [{k: v for k, v in c.items() if k in ("name", "role", "href", "checked", "selected", "expanded")}
                             for c in controls[:48]], "actions": actions}

    @staticmethod
    def target_matches(action, step):
        return matches(step.target, action.args.get("label", ""))

    def satisfied(self, step, state):
        if step.kind == "visit":
            return any(matches(step.target, label) for label in [state["title"], *state["headings"]])
        if step.kind in ("check", "uncheck"):
            return any(matches(step.target, c["name"]) and c["role"] in ("checkbox", "radio", "switch")
                       and c["checked"] == (step.kind == "check") for c in state["controls"])
        return False

    def _selected(self, action):
        args = action.args
        if (args.get("_snapshot") != self._snapshot_id or self.page is not self._scan_page
            or self.page.is_closed() or self.page.url != self._scan_url):
            raise AutomationError("Browser snapshot changed before dispatch; no input sent.")
        root = self._snapshots[args["_frame"]].get_property("nodes")
        handle = root.get_property(str(args["_node"]))
        root.dispose()
        element = handle.as_element()
        if element is None or not element.is_visible() or not element.is_enabled():
            handle.dispose()
            raise AutomationError("Selected original browser node is unavailable; no input sent.")
        # Bind the retained original node, never a newly queried index or selector.
        if self._signature(element) != args["_signature"]:
            element.dispose()
            raise AutomationError("Browser control changed during selection; no input sent.")
        if action.kind == "browser_fill" and not self._snapshots[args["_frame"]].evaluate(
                "(s,i) => s.nodes[i].isContentEditable ? s.nodes[i].innerText === s.values[i] : s.nodes[i].value === s.values[i]",
                args["_node"]):
            element.dispose()
            raise AutomationError("Browser field changed during selection; existing draft preserved.")
        binding = self._bind_element(element, args["label"])
        return self.validate(binding), binding

    def perform(self, action, step, cancel):
        self._cancel(cancel)
        if (action.args.get("_snapshot") != self._snapshot_id or self.page is not self._scan_page
                or self.page.url != self._scan_url):
            raise AutomationError("Browser snapshot changed before dispatch; no input sent.")
        kind, args, page = action.kind, action.args, self.page
        if kind == "browser_submit":
            try:
                field = self._last_field
                if (field is None or self.page is not self._last_page or self.page.url != self._last_url
                    or not field.evaluate("e => e.isConnected") or not field.is_visible() or not field.is_enabled()
                    or self._signature(field) != self._last_signature
                    or field.evaluate("e => e.isContentEditable ? e.innerText : e.value") != self._last_value):
                    raise AutomationError("Browser field changed before submit; draft preserved.")
            except AutomationError:
                raise
            except Exception:
                raise AutomationError("Browser field changed before submit; no input sent.") from None
            previous = page.url
            self._cancel(cancel)
            field.press("Enter", no_wait_after=True)
            for _ in range(20):
                self._cancel(cancel)
                if page.url != previous:
                    self._wait_document(page, cancel)
                    return self._page_result(page, "Browser form destination verified", self._status(page))
                page.wait_for_timeout(50)
            return Result(False, "Submit dispatched; no browser destination could be verified")
        if kind == "browser_new_tab":
            self.page = self.context.new_page()
            self.page.bring_to_front()
            return Result(self.page in self.context.pages, "New browser tab verified")
        if kind == "browser_close_tab":
            open_pages = [p for p in self.context.pages if not p.is_closed()]
            if len(open_pages) <= 1:
                raise AutomationError("Cannot close the last remaining browser tab.")
            before_count = len(open_pages)
            closing = self.page
            closing.close()
            remaining = [p for p in self.context.pages if not p.is_closed()]
            self.page = remaining[-1] if remaining else None
            if self.page is not None:
                self.page.bring_to_front()
            return Result(closing.is_closed() and len(remaining) < before_count, "Closed browser tab verified")
        if kind == "browser_switch_tab":
            target, url = self._tab_refs[args["_tab"]]
            if target.is_closed() or target.url != url or target not in self.context.pages:
                raise AutomationError("Browser tab changed before selection.")
            self.page = target
            self.page.bring_to_front()
            return Result(self.page is target and target.url == url, "Selected browser tab verified")
        if kind in ("browser_back", "browser_forward"):
            previous = page.url
            response = (page.go_back if kind == "browser_back" else page.go_forward)(wait_until="commit", timeout=15000)
            self._wait_document(page, cancel)
            result = self._page_result(page, "Browser history destination verified", response.status if response else None)
            return Result(result.verified and page.url != previous, result.detail)
        if kind == "browser_reload":
            response = page.reload(wait_until="domcontentloaded", timeout=15000)
            self._wait_document(page, cancel)
            return self._page_result(page, "Browser page reload verified", response.status if response else None)
        if kind == "browser_scroll":
            direction = args["_direction"]
            if direction in ("top", "bottom"):
                target_js = """(dir) => {
                    const docEl = document.scrollingElement || document.documentElement;
                    const beforeWin = window.scrollY;
                    const beforeDoc = docEl ? docEl.scrollTop : 0;
                    const y = dir === 'top' ? 0 : Math.max(docEl ? docEl.scrollHeight : 0, document.body ? document.body.scrollHeight : 0, 100000);
                    window.scrollTo(0, y);
                    if (docEl) docEl.scrollTop = y;
                    return window.scrollY !== beforeWin || (docEl && docEl.scrollTop !== beforeDoc);
                }"""
                moved = page.evaluate(target_js, direction)
                return Result(bool(moved), f"Browser scroll to {direction} verified")
            delta = -650 if direction == "up" else 650
            state_js = """() => {
                const vw = window.innerWidth || 1280, vh = window.innerHeight || 720;
                const docEl = document.scrollingElement || document.documentElement;
                let best = null, bestArea = 0;
                const check = el => {
                    if (!el || el === document.documentElement || el === document.body) return;
                    const style = getComputedStyle(el);
                    if (!/(auto|scroll|overlay)/.test(style.overflowY)) return;
                    if (el.scrollHeight <= el.clientHeight + 4) return;
                    const r = el.getBoundingClientRect();
                    if (r.width < 120 || r.height < 120) return;
                    const area = r.width * r.height;
                    if (area > bestArea) { bestArea = area; best = el; }
                };
                const hit = document.elementFromPoint(vw / 2, vh / 2);
                for (let cur = hit; cur; cur = cur.parentElement) check(cur);
                if (!best) {
                    let count = 0;
                    for (const el of document.querySelectorAll('main, [role="main"], div, section')) {
                        if (++count > 400) break;
                        check(el);
                    }
                }
                const useDoc = docEl && docEl.scrollHeight > docEl.clientHeight + 4 && (!best || bestArea < vw * vh * 0.25);
                const target = useDoc ? docEl : (best || docEl);
                const rect = !useDoc && best ? best.getBoundingClientRect() : null;
                const cx = rect ? Math.max(1, Math.min(vw - 1, rect.left + rect.width / 2)) : vw / 2;
                const cy = rect ? Math.max(1, Math.min(vh - 1, rect.top + rect.height / 2)) : vh / 2;
                return {winY: window.scrollY, targetTop: target ? target.scrollTop : 0, cx, cy, isDoc: useDoc};
            }"""
            before = page.evaluate(state_js)
            try:
                page.mouse.move(before["cx"], before["cy"])
            except Exception:
                pass
            page.mouse.wheel(0, delta)
            for _ in range(10):
                self._cancel(cancel)
                now = page.evaluate(state_js)
                if now["winY"] != before["winY"] or now["targetTop"] != before["targetTop"]:
                    return Result(True, "Browser scroll position verified")
                page.wait_for_timeout(25)
            # Fallback for SPA containers that intercept wheel events: scroll the resolved container directly.
            moved = page.evaluate(
                """(delta) => {
                    const vw = window.innerWidth || 1280, vh = window.innerHeight || 720;
                    const docEl = document.scrollingElement || document.documentElement;
                    const beforeWin = window.scrollY;
                    let best = null, bestArea = 0;
                    const check = cur => {
                        if (!cur || cur === document.documentElement || cur === document.body) return;
                        const style = getComputedStyle(cur);
                        if (!/(auto|scroll|overlay)/.test(style.overflowY)) return;
                        if (cur.scrollHeight <= cur.clientHeight + 4) return;
                        const r = cur.getBoundingClientRect();
                        if (r.width >= 120 && r.height >= 120 && r.width * r.height > bestArea) {
                            bestArea = r.width * r.height;
                            best = cur;
                        }
                    };
                    const hit = document.elementFromPoint(vw / 2, vh / 2);
                    for (let cur = hit; cur; cur = cur.parentElement) check(cur);
                    if (!best) {
                        let count = 0;
                        for (const el of document.querySelectorAll('main, [role="main"], div, section')) {
                            if (++count > 400) break;
                            check(el);
                        }
                    }
                    if (best) {
                        const prev = best.scrollTop;
                        best.scrollBy(0, delta);
                        if (best.scrollTop !== prev) return true;
                    }
                    if (docEl) {
                        const prev = docEl.scrollTop;
                        window.scrollBy(0, delta);
                        if (window.scrollY !== beforeWin || docEl.scrollTop !== prev) return true;
                    }
                    return false;
                }""",
                delta,
            )
            if moved:
                return Result(True, "Browser scroll position verified")
            return Result(False, "No browser scroll movement was verified")
        element, binding = self._selected(action)
        self._cancel(cancel)
        if kind == "browser_select":
            options = element.evaluate("e => e.tagName === 'SELECT' ? Array.from(e.options).filter(o=>!o.disabled).map(o=>o.label) : []")
            if args["_option"] not in options:
                raise AutomationError("Browser option changed before selection.")
            element.select_option(label=args["_option"])
            return Result(element.evaluate("e => e.selectedOptions[0]?.label") == args["_option"], "Browser option read back")
        if kind == "browser_check":
            native = element.evaluate("e => e.tagName === 'INPUT' && ['checkbox','radio'].includes(e.type)")
            if native:
                element.set_checked(args["_checked"])
                return Result(element.is_checked() == args["_checked"], "Browser checkbox state read back")
            wanted = "true" if args["_checked"] else "false"
            if element.get_attribute("aria-checked") != wanted:
                element.click(no_wait_after=True)
            return Result(element.get_attribute("aria-checked") == wanted, "Browser checked state read back")
        if kind == "browser_fill":
            result = self.execute(kind, {**binding, "text": args["text"]}, cancel)
            if result.verified:
                if self._last_field is not None:
                    self._last_field.dispose()
                self._last_field = element.evaluate_handle("e => e").as_element()
                self._last_page, self._last_url = page, page.url
                self._last_label, self._last_signature = args["label"], binding["signature"]
                self._last_value = args["text"].replace("\r\n", "\n")
            return result
        if kind != "browser_click":
            raise AutomationError("Unsupported browser action.")
        # This uses target-specific URL/tab/ARIA verification, not body fingerprints.
        return self.execute(kind, binding, cancel)

    def close(self):
        self.release_snapshot()
        if self._last_field is not None:
            try:
                self._last_field.dispose()
            except Exception:
                pass
            self._last_field = None
        super().close()
