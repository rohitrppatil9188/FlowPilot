"""Grounded external planning on the existing GUI automation worker.

No desktop backend is created here. The owner supplies its existing backend,
selector and cancellation control. Proposals never carry execution bindings or
file authority; references are private, fresh and consumed before dispatch.
"""

import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from types import SimpleNamespace

from .engine import Engine, GoalRunner
from .goals import GoalContext
from .models import AutomationError, Cancelled, Observation, StaleBinding
from .planning import PlanningFrame
from .task_state import TaskProgress


@dataclass
class Session:
    id: str
    context: GoalContext
    progress: TaskProgress
    boundary: object = None
    history: list = field(default_factory=list)
    touched: float = field(default_factory=time.monotonic)
    frame: object = None
    frame_id: str = ""
    frame_at: float = 0
    scope: str = ""
    query: str = ""
    uncertain: bool = False
    journal_id: str | None = None
    output_window: dict | None = None
    settled_actions: int = -1
    # Bound identities of dispatched operations with their settled-state marker,
    # so a planner cannot loop one identical input through unchanged UI.
    executed_marks: list = field(default_factory=list)


class PlannerRuntime:
    def __init__(self, backend, selector, confirm=None, emit=None, *, require_approval=True, observe=None):
        self.backend, self.selector = backend, selector
        self.confirm, self.emit = confirm, emit or (lambda event: None)
        self.require_approval = require_approval
        self.observe_scope = observe or self._observe_scope
        self.session = None

    def handle(self, request, cancel):
        if cancel.is_set():
            raise Cancelled("Cancelled before planner request.")
        if not isinstance(request, dict) or not isinstance(request.get("op"), str):
            raise AutomationError("Invalid planner request.")
        self.backend.candidate_cancel = cancel
        op = request["op"]
        fields = {
            "start": {"op", "goal", "authorized_mkdir"},
            "observe": {"op", "session", "app", "query"},
            "interpret": {"op", "session", "requirements"},
            "act": {"op", "session", "frame", "step", "operations", "outcome", "requirement"},
            "end": {"op", "session"},
        }
        if op not in fields or set(request) - fields[op]:
            raise AutomationError("Invalid planner request fields; proposals cannot confer authority.")
        if op == "start":
            return self._start(request)
        session = self.session
        if not session or request.get("session") != session.id:
            raise AutomationError("Planner session is absent or has changed.")
        if time.monotonic() - session.touched > 900:
            self.session = None
            raise AutomationError("Planner session expired; its exact path grants were revoked.")
        session.touched = time.monotonic()
        if op == "end":
            self.session = None
            complete = session.progress.completion_status() == "complete" and not session.uncertain
            if complete and getattr(self.backend, "journal", None):
                self.backend.journal.complete(session.journal_id, outcome=session.progress.proof())
            self.emit({"status": "complete" if complete else "unverified",
                       "detail": "Planner session ended; scoped permissions revoked" +
                                 ("; all original outcomes verified" if complete else "; original task remains unverified")})
            return {"status": "ended", "progress": session.progress.public_state()}
        if op == "interpret":
            items = request.get("requirements")
            if not isinstance(items, list) or not 1 <= len(items) <= 20:
                raise AutomationError("Supply bounded typed interpretations of original requirements.")
            for item in items:
                if not isinstance(item, dict) or not {"id", "kind", "expected"} <= set(item) or set(item) - {
                        "id", "kind", "expected", "binding", "persistent"}:
                    raise AutomationError("Invalid typed requirement fields.")
                session.progress.override_requirement(item["id"], **{k: v for k, v in item.items() if k != "id"})
            session.frame_id = ""
            return {"status": "interpreted", "progress": session.progress.public_state()}
        if op == "observe":
            scope, query = request.get("app", ""), request.get("query", "")
            if not isinstance(scope, str) or len(scope) > 200 or not isinstance(query, str) or len(query) > 1200:
                raise AutomationError("Invalid scoped observation request.")
            session.scope, session.query = scope, query
            return self._snapshot(session)
        return self._act(session, request, cancel)

    def _start(self, request):
        if self.session and time.monotonic() - self.session.touched <= 900:
            raise AutomationError("An active planner session must be ended before starting another.")
        context = GoalContext.from_text(request.get("goal"))
        task_id = str(uuid.uuid4())
        boundary = getattr(self.backend, "boundary", None)
        paths = request.get("authorized_mkdir", [])
        if not isinstance(paths, list) or len(paths) > 10 or any(not isinstance(p, str) for p in paths):
            raise AutomationError("Invalid exact mkdir authorization from the trusted local controller.")
        if paths:
            if boundary is None:
                raise AutomationError("This backend has no exact path permission boundary.")
            grants = tuple(boundary.authorize_mkdir(path, task_id=task_id) for path in paths)
            boundary = boundary.with_grants(task_id=task_id, grants=grants)
        self.session = Session(task_id, context, TaskProgress.from_goal(context), boundary)
        if getattr(self.backend, "journal", None):
            self.session.journal_id = self.backend.journal.begin(context)
            self.emit({"status": "task_started", "task_id": self.session.journal_id,
                       "detail": "Planner task receipt: " + self.session.journal_id})
        self.emit({"status": "planner_started", "detail": "External planner connected to this FlowPilot worker"})
        return {"status": "started", "session": task_id, "progress": self.session.progress.public_state()}

    def _observe_scope(self, app, query):
        # Empty scope is for local file/audio tools; never inspect an unrelated app.
        if not app:
            return Observation()
        from .native import window_is_main, window_matches_app

        entries = tuple(self.backend.apps.exact(app))
        if not entries:
            return Observation(notes=["No exact installed application identity matches this scope."])
        windows = [w for w in self.backend.native.windows() if any(window_matches_app(entry, w) for entry in entries)]
        main = [w for w in windows if window_is_main(w)]
        current = [w for w in main if w["hwnd"] == self.backend.native.target]
        foreground = [w for w in main if w["hwnd"] == self.backend.native.gui.GetForegroundWindow()]
        chosen = current or foreground or (main if len(main) == 1 else [])
        if len(chosen) != 1:
            return Observation(windows=windows, notes=["Choose an exact app/window before in-app interaction."])
        self.backend.set_target(chosen[0]["hwnd"])
        observed = self.backend.observe(query=query)
        permitted = {w["hwnd"] for w in windows}
        if observed.foreground not in permitted:
            return Observation(windows=windows, notes=["Scoped window changed; no unrelated controls exported."])
        observed.windows = [w for w in observed.windows if w["hwnd"] in permitted]
        return observed

    def _snapshot(self, session):
        session.frame, session.frame_id = None, ""
        try:
            def read():
                return (self._observe_output_window(session.output_window, session.query)
                        if not session.scope and session.output_window is not None
                        else self.observe_scope(session.scope, session.query))

            # Reuse the existing bounded read-only settling loop on this worker.
            # The adapter cannot execute and does not construct another OS backend.
            observer = GoalRunner(SimpleNamespace(observe=read), None, emit=self.emit)
            observer._marker = self._settling_marker
            recent = session.history if len(session.history) > session.settled_actions else []
            observation = observer.observe_ready_goal(session.context, recent, self.backend.candidate_cancel)
            if observation.interaction_ready is not False:
                session.settled_actions = len(session.history)
        except Cancelled:
            raise
        except AutomationError as exc:
            return {"status": "observation_unavailable", "session": session.id, "frame": "",
                    "detail": str(exc), "progress": session.progress.public_state()}
        session.progress.observe(observation, getattr(self.backend, "read_requirement", None))
        observation.task_progress = session.progress.public_state()
        apps = tuple(self.backend.apps.exact(session.scope)) if session.scope else ()
        session.frame = PlanningFrame(observation, apps, session.history)
        session.frame_id, session.frame_at = str(uuid.uuid4()), time.monotonic()
        # The static tool catalog rides only on a session's first frame; the
        # native/bridge planners already hold it from their start payload.
        return {"status": "observed", "session": session.id, "frame": session.frame_id,
                "state": session.frame.public(session.context, include_tools=not session.history)}

    @staticmethod
    def _settling_marker(observation):
        # Provider IDs/rectangles may churn while the same page is stable.
        # Exact IDs are still freshly bound and revalidated before every input.
        controls = [(c.get("name"), c.get("type"), c.get("enabled"), c.get("selected"),
                     c.get("checked"), c.get("current_page")) for c in observation.controls if c.get("name")]
        landmarks = [(c.get("name"), c.get("role"), c.get("heading_level")) for c in observation.landmarks]
        windows = [(w.get("hwnd"), w.get("pid"), w.get("class_name")) for w in observation.windows]
        return repr((observation.foreground, observation.title, observation.uia_generation, windows, controls, landmarks))

    def _observe_output_window(self, binding, query):
        """A verified folder tool's returned window is a fresh followup capability.

        No app-name guess or arbitrary current foreground can inherit this scope.
        """
        windows = [w for w in self.backend.native.windows() if w.get("hwnd") == binding.get("hwnd")
                   and w.get("pid") == binding.get("pid") and w.get("class_name") == binding.get("class_name")
                   and w.get("shell_folder") is True and not w.get("owner") and not w.get("cloaked")
                   and w.get("on_current_desktop") is not False]
        if len(windows) != 1:
            return Observation(notes=["Prior tool output window is no longer valid; no unrelated controls exported."])
        self.backend.set_target(windows[0]["hwnd"])
        observed = self.backend.observe(query=query)
        if observed.foreground != windows[0]["hwnd"]:
            return Observation()
        observed.windows = windows
        return observed

    @contextmanager
    def _scope(self, session):
        old = getattr(self.backend, "boundary", None)
        files = getattr(self.backend, "files", None)
        if session.boundary is not None:
            self.backend.boundary = session.boundary
            if files:
                files.boundary = session.boundary
        try:
            yield
        finally:
            if session.boundary is not None:
                self.backend.boundary = old
                if files:
                    files.boundary = old

    @staticmethod
    def _check_reference(frame, operation, fresh):
        target = operation.get("target")
        folder_ref = operation.get("args", {}).get("folder_ref") if operation.get("kind") == "open_path" else None
        if folder_ref is not None:
            original = frame.windows.get(folder_ref) if isinstance(folder_ref, str) else None
            current = next((w for w in fresh.windows if original and w.get("hwnd") == original.get("hwnd")), None)
            if (not original or not current or fresh.foreground != original.get("hwnd")
                or original.get("shell_folder") is not True or current.get("shell_folder") is not True
                or any(original.get(k) != current.get(k) for k in ("pid", "title", "class_name", "folder_path"))):
                raise StaleBinding("Observed folder reference changed before navigation; reobserve its real location.")
        current_input = target == "current" and operation.get("kind") in ("keys", "type_text", "clear_text", "scroll")
        if current_input and (not frame.observation.foreground or fresh.foreground != frame.observation.foreground
                              or fresh.uia_generation != frame.observation.uia_generation):
            raise StaleBinding("Current input target changed; a replacement window cannot inherit its input.")
        if target in frame.controls:
            control = frame.controls[target]
            if fresh.foreground != frame.observation.foreground or fresh.uia_generation != frame.observation.uia_generation:
                raise StaleBinding("Planner window or UIA worker changed before dispatch.")
            matches = [c for c in fresh.controls if c.get("runtime_id") == control.get("runtime_id")]
            if len(matches) != 1 or any(matches[0].get(key) != control.get(key)
                                       for key in ("name", "type", "enabled", "patterns")):
                raise StaleBinding("Planner control changed before dispatch; fresh choices are required.")
        if target in frame.windows or target in frame.controls or current_input:
            hwnd = frame.windows[target]["hwnd"] if target in frame.windows else frame.observation.foreground
            original = next((w for w in frame.observation.windows if w["hwnd"] == hwnd), None)
            current = next((w for w in fresh.windows if w["hwnd"] == hwnd), None)
            if original is None or current is None or any(original.get(k) != current.get(k) for k in ("pid", "title", "class_name")):
                raise StaleBinding("Planner target window identity changed before dispatch.")

    @staticmethod
    def _outcome(frame, value):
        if value is None:
            return None
        from .planner_outcomes import OutcomeSpec, ReadbackAnchor

        if not isinstance(value, dict) or set(value) - {"kind", "target", "property", "comparison", "expected"}:
            raise AutomationError("Invalid expected outcome fields.")
        values = dict(value)
        target = values.pop("target", None)
        if values.get("kind") == "control_property":
            control = frame.controls.get(target)
            if control is None:
                raise AutomationError("Readback must anchor a control observed before dispatch.")
            values["anchor"] = ReadbackAnchor.capture(frame.observation, control["runtime_id"])
        elif target is not None:
            raise AutomationError("This outcome kind does not accept a control target.")
        return OutcomeSpec(**values)

    def _act(self, session, request, cancel):
        if session.uncertain:
            raise AutomationError("A prior dispatch has an uncertain effect; end and reconcile this session before more input.")
        if not session.frame_id or request.get("frame") != session.frame_id:
            raise AutomationError("Planner frame is absent, consumed or replaced; reobserve before execution.")
        frame = session.frame
        session.frame_id = ""  # Consumption precedes every binding, provider call and dispatch.
        operations, step = request.get("operations"), request.get("step")
        if not isinstance(operations, list) or not 1 <= len(operations) <= 12 or not isinstance(step, str) or not step.strip() or len(step) > 1000:
            raise AutomationError("Planner step requires a bounded instruction and grounded operation choices.")
        if len(session.history) >= 30:
            raise AutomationError("Planner session reached its action limit.")
        dispatched = False
        try:
            if time.monotonic() - session.frame_at > 120:
                raise StaleBinding("Planner frame expired before dispatch.")
            fresh = (self._observe_output_window(session.output_window, session.query)
                     if not session.scope and session.output_window is not None
                     else self.observe_scope(session.scope, session.query))
            for op in operations:
                if not isinstance(op, dict):
                    raise AutomationError("Invalid proposed operation.")
                self._check_reference(frame, op, fresh)
            original_frame = frame
            frame = replace(frame, observation=fresh)
            # Preserve original opaque ref mappings, rather than reindexing a changed tree.
            frame.controls, frame.windows, frame.installed = original_frame.controls, original_frame.windows, original_frame.installed
            with self._scope(session):
                session.progress.observe(fresh, getattr(self.backend, "read_requirement", None))
                fresh.task_progress = session.progress.public_state()
                outcome = self._outcome(original_frame, request.get("outcome"))
                requirement = request.get("requirement")
                if requirement is not None and not any(r.id == requirement for r in session.progress.requirements):
                    raise AutomationError("Outcome must refer to an original task requirement.")
                if outcome is not None and requirement is None:
                    raise AutomationError("Expected task outcomes require an original requirement id.")
                proposals = [frame.resolve({"status": "action", "remaining": [step], "operation": op}, session.context,
                                            outcome_kind=outcome.kind if outcome else None) for op in operations]
                actions = []
                for choice in proposals:
                    for bound in choice.bind(self.backend):
                        args = dict(bound.args)
                        if outcome is not None:
                            args.update(_expected_outcome=asdict(outcome), _requirement_id=requirement)
                        actions.append(replace(bound, id="b" + str(len(actions)), args=args))
                fresh.task_progress["planner_step"] = {"instruction": step, "requirement": requirement,
                    "operations": [op["kind"] for op in operations]}
                engine = Engine(self.backend, self.selector, self.confirm, self.emit, require_approval=self.require_approval)
                engine.task_id = session.journal_id
                index = len(session.history)
                self.backend.candidate_cancel = cancel
                route = "jev"

                # A changed target returns to the planner; never silently regenerate its choices.
                state_mark = self._settling_marker(fresh)

                def executed_identity(action):
                    control = action.args.get("control") or {}
                    identity = tuple(control.get("runtime_id") or ()) or ("hwnd", action.target_hwnd)
                    essentials = tuple(sorted((key, value) for key, value in action.args.items() if key in (
                        "text", "path", "label", "state", "amount", "level", "delta", "enabled",
                        "page", "keys", "relative_path", "folder_ref")))
                    return action.kind, identity, essentials

                def choose():
                    nonlocal route
                    direct = getattr(self.backend, "direct_action", None)
                    selected = direct(proposals[0].intent, actions) if direct and len(proposals) == 1 else None
                    route = "local" if selected is not None else "jev"
                    self.emit({"status": "selection_route", "kind": proposals[0].intent.kind, "route": route})
                    self.emit({"status": "selecting", "detail": "Unique exact tool bound locally" if selected is not None
                               else "Jev choosing the grounded planner step"})
                    if selected is None:
                        selected = self.selector.select_goal(session.context.public_goal, fresh, actions, session.history, cancel)
                    if selected not in actions:
                        raise AutomationError("Jev did not select an executable planner choice.")
                    if (executed_identity(selected), state_mark) in session.executed_marks:
                        raise AutomationError(
                            "This exact operation already ran in the current unchanged state; choose a different "
                            "operation or interpret/verify the outcome it produced. No input was repeated.")
                    if outcome is not None:
                        session.progress.bind_outcome(requirement, outcome, fresh, action=selected)
                    return selected, fresh

                action, _ = engine.prepare_current(index, cancel, choose, refresh_stale=False)
                self.emit({"status": "executing", "detail": action.description})
                dispatched = True
                result = engine.execute_bound(action, index, cancel, retry=False)
                if result.verified and action.kind == "open_path":
                    session.output_window = next((dict(w) for w in self.backend.native.windows()
                        if w.get("hwnd") == self.backend.native.target and w.get("pid") and w.get("shell_folder") is True), None)
                session.executed_marks.append((executed_identity(action), state_mark))
                session.progress.record(action, result, fresh)
                session.history.append({"verified": result.verified, "kind": action.kind,
                    "description": action.description, "args": dict(action.args), "target_hwnd": action.target_hwnd,
                    "detail": result.detail, "operation": result.operation, "effect_verified": result.effect_verified})
                self.emit({"status": "verified" if result.verified else "unverified", "detail": result.detail})
                session.uncertain = not result.verified
                after = self._snapshot(session)
                return {"status": "executed" if result.verified else "uncertain", "kind": action.kind,
                        "selection_route": route,
                        "verified": result.verified, "effect_verified": result.effect_verified,
                        "requirement_verified": bool(requirement is not None and next(
                            r.verified for r in session.progress.requirements if r.id == requirement)),
                        "detail": result.detail, "observation": after}
        except Cancelled:
            if dispatched:
                session.uncertain = True
            raise
        except Exception as exc:
            if dispatched:
                session.uncertain = True
                session.history.append({"verified": False, "kind": action.kind,
                                        "description": "Dispatched once; effect uncertain", "uncertain": True})
            self.emit({"status": "planner_recovery", "detail": "Planner needs fresh evidence; no action will be replayed"})
            reason = getattr(exc, "reason", type(exc).__name__)
            return {"status": "uncertain" if dispatched else "needs_replan", "reason": reason,
                    "detail": str(exc), "observation": self._snapshot(session)}
