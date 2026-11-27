import json
import os
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from .models import AutomationError, Cancelled, NoAvailableControl, StaleBinding
from .policy import confirmation_reason


class Engine:
    def __init__(self, backend, selector, confirm=None, emit=None, *, require_approval=True):
        self.backend, self.selector = backend, selector
        self.confirm = confirm or (lambda action, reason: False)
        self.emit = emit or (lambda event: None)
        self.journal = getattr(backend, "journal", None)
        self.task_id = None
        self.review_seconds = 0
        self.require_approval = require_approval

    def timed(self, phase, kind, operation):
        started = time.perf_counter()
        try:
            return operation()
        finally:
            self.emit(
                {
                    "status": "timing",
                    "phase": phase,
                    "kind": kind,
                    "duration_ms": (time.perf_counter() - started) * 1000,
                }
            )

    def _begin_journal(self, plan, resume_task_id=None):
        if not self.journal:
            if resume_task_id:
                raise AutomationError("This backend has no durable task journal for resume.")
            return 0
        self.task_id = resume_task_id or self.journal.begin(plan)
        self.emit({"status": "task_started", "task_id": self.task_id, "detail": "Task receipt: " + self.task_id})
        if resume_task_id:
            recheck = getattr(self.backend, "recheck_checkpoint", None)

            def check_step(index, stored):
                if not recheck:
                    return False
                with self._mkdir_scope(plan.steps[index]):
                    return bool(recheck(plan.steps[index], stored))

            return self.journal.resume(self.task_id, plan, check_step)
        return 0

    def _prepare_receipt(self, action, index):
        from .jev import public_action, redact_request

        self.emit({"status": "action_selected", "step": index + 1,
                   "action": redact_request({"id": action.id, **public_action(action, True)}, [action])})
        if self.journal:
            self.journal.prepared(self.task_id, index, action)

    def prepare_current(self, index, cancel, choose, *, refresh_stale=True):
        """Refresh an unexecuted stale choice once; approval never survives refresh."""
        for refresh in (False, True) if refresh_stale else (True,):
            self._check(cancel)
            action, observation = choose()
            if action.kind == "goal_done":
                return action, observation
            try:
                self.timed("validation", action.kind, lambda: self.backend.validate(action))
                self._prepare_receipt(action, index)
                reason = confirmation_reason(action) if self.require_approval else None
                if reason:
                    self.emit({"status": "confirmation", "step": index + 1, "detail": action.description})
                    started = time.monotonic()
                    try:
                        approved = self.confirm(action, reason)
                    finally:
                        seconds = max(0, time.monotonic() - started)
                        self.review_seconds += seconds
                        self.emit({"status": "timing", "phase": "review", "kind": action.kind,
                                   "duration_ms": seconds * 1000})
                    if not approved:
                        raise Cancelled("Confirmation declined; the action was not executed.")
                    handover = getattr(self.backend, "approval_completed", None)
                    if handover:
                        handover(action, cancel)
                self._check(cancel)
                self.timed("validation", action.kind, lambda: self.backend.validate(action))
                return action, observation
            except StaleBinding:
                if refresh:
                    raise
                self.emit({"status": "recovery", "step": index + 1,
                           "detail": "Window changed before dispatch; refreshing choices and review once"})
        raise AutomationError("Fresh action binding was unavailable.")

    def execute_bound(self, action, index, cancel, *, retry=True):
        if self.journal:
            self.journal.dispatched(self.task_id, index)
        try:
            for attempt in range(2 if retry and action.retry_safe else 1):
                try:
                    result = self.timed("execution", action.kind, lambda: self.backend.execute(action, cancel))
                    break
                except Cancelled:
                    raise
                except Exception:
                    if not retry or not action.retry_safe or attempt == 1:
                        raise
                    self.emit({"status": "retry", "step": index + 1, "detail": "Retrying an idempotent action once"})
                    if cancel.wait(0.5):
                        raise Cancelled("Cancelled before retry.")
                    self.backend.validate(action)
            from .jev import redact_request

            self.emit({"status": "action_result", "step": index + 1, "kind": action.kind,
                       "verified": result.verified, "detail": redact_request(result.detail, [action])})
            if self.journal:
                if result.verified:
                    self.journal.verified(self.task_id, index)
                else:
                    self.journal.failed(self.task_id, index, AutomationError("Receipt unavailable"))
            return result
        except Exception as exc:
            if self.journal and self.journal.load(self.task_id)["steps"][str(index)]["status"] == "dispatched":
                self.journal.failed(self.task_id, index, exc)
            raise

    @contextmanager
    def _mkdir_scope(self, step):
        """Issue single-step pinned TaskPathGrants for user-authored mkdir/copy/move outside default roots.

        Protected directories (Windows, Program Files, ProgramData, Recycle Bin),
        drive roots, symlinks/junctions, reserved names, and nonexistent parents
        all remain strictly blocked by PathBoundary.authorize_path.
        """
        if step.kind not in ("mkdir", "copy", "move"):
            yield
            return
        boundary = getattr(self.backend, "boundary", None)
        authorize = getattr(boundary, "authorize_path", None) or getattr(boundary, "authorize_mkdir", None)
        if boundary is None or authorize is None:
            yield
            return
        from .path_capabilities import PathBoundaryError

        raw_paths = []
        if step.kind == "mkdir":
            raw_path = step.args.get("path")
            if not isinstance(raw_path, str):
                yield
                return
            raw_paths.append(raw_path)
        else:
            src_raw = step.args.get("source")
            dst_raw = step.args.get("destination")
            if not isinstance(src_raw, str) or not isinstance(dst_raw, str):
                yield
                return
            nav = getattr(self.backend, "navigation", None)
            aliases = getattr(boundary, "aliases", {})
            cur_dir = None
            if nav is not None and callable(getattr(nav, "current_folder", None)):
                try:
                    cur_dir = nav.current_folder()
                except Exception:
                    cur_dir = None

            def _expand(val):
                parts = val.replace("\\", "/").split("/", 1)
                base = aliases.get(parts[0].lower())
                if base is not None:
                    return str(base / parts[1]) if len(parts) == 2 and parts[1] else str(base)
                if Path(val).is_absolute():
                    return val
                if cur_dir is not None:
                    return str(Path(cur_dir) / val)
                return val

            src_exp = _expand(src_raw)
            dst_exp = _expand(dst_raw)
            raw_paths.append(src_exp)
            # If destination is an existing directory (including a drive root like D:/ or alias like Desktop),
            # ONLY check/grant the concrete target child (dst / src.name), NEVER the root itself.
            dst_candidate = Path(dst_exp)
            if dst_candidate.is_absolute() and dst_candidate.is_dir():
                raw_paths.append(str(dst_candidate / Path(src_exp).name))
            else:
                raw_paths.append(dst_exp)

        needed = []
        for raw_path in raw_paths:
            try:
                boundary.resolve(raw_path, operation=step.kind)
                continue
            except PathBoundaryError as exc:
                if exc.code != "outside_roots":
                    raise
            if not Path(raw_path).is_absolute():
                raise PathBoundaryError(
                    "outside_roots",
                    "Path is outside configured file roots.",
                    path=raw_path,
                    operation=step.kind,
                )
            if os.name == "nt":
                anchor = Path(raw_path).anchor
                if anchor:
                    from .navigation import local_drives

                    drives = local_drives()
                    normalized_anchor = anchor.rstrip("\\/").upper() + "\\"
                    if drives and normalized_anchor not in {d.upper() for d in drives}:
                        drive_label = normalized_anchor.rstrip("\\")
                        available = ", ".join(drives)
                        raise AutomationError(
                            f"Drive {drive_label} is not available on this PC. Available drives: {available}."
                        )
            needed.append(raw_path)

        if not needed:
            yield
            return
        grant_id = self.task_id or str(uuid.uuid4())
        grants = []
        for raw_path in needed:
            if hasattr(boundary, "authorize_path"):
                grants.append(boundary.authorize_path(raw_path, task_id=grant_id, operation=step.kind))
            else:
                grants.append(boundary.authorize_mkdir(raw_path, task_id=grant_id))
        scoped = boundary.with_grants(task_id=grant_id, grants=tuple(grants))
        files = getattr(self.backend, "files", None)
        self.backend.boundary = scoped
        if files is not None:
            files.boundary = scoped
        try:
            yield
        finally:
            self.backend.boundary = boundary
            if files is not None:
                files.boundary = boundary

    def run(self, plan, cancel, resume_task_id=None):
        self._check(cancel)
        # Resolve every installed-app launch before earlier steps can have effects.
        preflight = getattr(self.backend, "preflight", None)
        if preflight:
            self.timed("preflight", "plan", lambda: preflight(plan))
        if hasattr(self.backend, "candidate_cancel"):
            self.backend.candidate_cancel = cancel
        first = self._begin_journal(plan, resume_task_id or getattr(plan, "resume_task_id", None))
        results = []
        for index, step in enumerate(plan.steps):
            if index < first:
                continue
            self._check(cancel)
            self.emit(
                {"status": "observing", "step": index + 1, "total": len(plan.steps), "detail": step.kind}
            )
            # Only this parsed step is supplied; Jev cannot reorder the full plan.
            request = (
                step.kind
                + " "
                + json.dumps({k: v for k, v in step.args.items() if k != "text"}, ensure_ascii=False)
            )

            with self._mkdir_scope(step):
                def select_current():
                    observation, candidates = self.available(step, cancel)
                    self.emit({"status": "selecting", "step": index + 1, "detail": step.kind})

                    def choose():
                        resolve = getattr(self.backend, "direct_action", None)
                        local = resolve(step, candidates) if resolve else None
                        self.emit({"status": "selection_route", "kind": step.kind, "route": "local" if local else "jev"})
                        self._check(cancel)
                        return local or self.selector.select(request, observation, candidates, cancel)

                    action = self.timed("selection", step.kind, choose)
                    if action not in candidates:
                        raise AutomationError("Selector returned an action outside the candidate set.")
                    return action, observation

                action, _ = self.prepare_current(index, cancel, select_current)
                self.emit({"status": "executing", "step": index + 1, "detail": action.description})
                result = self.execute_bound(action, index, cancel)
            self._check(cancel)
            self.emit(
                {
                    "status": "verified" if result.verified else "unverified",
                    "step": index + 1,
                    "detail": result.detail,
                }
            )
            results.append(result)
            if not result.verified:
                raise AutomationError(
                    "Action not verified: "
                    + result.detail
                    + ". Sequence stopped to prevent cascading errors."
                )
        if self.journal:
            self.journal.complete(self.task_id)
        self.emit({"status": "complete", "detail": f"{len(results)} actions verified"})
        return results

    def available(self, step, cancel):
        """Allow UI transitions to settle without replaying a launch, click or input."""
        if hasattr(self.backend, "candidate_cancel"):
            self.backend.candidate_cancel = cancel
        last = None
        observe_for = getattr(self.backend, "observe_for", None)
        for delay in (0, 0.15, 0.3, 0.6):
            self._check(cancel)
            if delay and cancel.wait(delay):
                raise Cancelled("Cancelled while waiting for application controls.")
            observation = self.timed("observation", step.kind, lambda: observe_for(step) if observe_for else self.backend.observe())
            try:
                candidates = self.timed("candidates", step.kind, lambda: self.backend.candidates(step, observation))
            except NoAvailableControl as exc:
                last = exc
                candidates = []
            if candidates:
                return observation, candidates
        if last:
            raise last
        raise AutomationError("No available action for this step after waiting for its controls. Focus the correct window or check the path.")

    @staticmethod
    def _check(cancel):
        if hasattr(cancel, "checkpoint"):
            cancel.checkpoint()
        if cancel.is_set():
            raise Cancelled("Cancelled. Completed actions are not rolled back.")


class GoalRunner(Engine):
    """Choose from the current OS action space, observing again after each action.

    The selector can only select an existing bound action, never generate code or
    arguments. A 'done' answer reports observed actions for the user to review.
    """

    def __init__(self, backend, selector, confirm=None, emit=None, source=None, *, require_approval=True):
        super().__init__(backend, selector, confirm, emit, require_approval=require_approval)
        self.source = source

    def run(self, context, cancel):
        self._check(cancel)
        if not hasattr(self.selector, "select_goal"):
            raise AutomationError(
                "Flexible desktop goals require Jev mode; use a precise command in offline mode."
            )
        if self.source is None:
            from .goals import GoalCandidates

            self.source = GoalCandidates(self.backend)
        self.source.cancel = cancel
        from .task_state import TaskProgress

        self.progress = TaskProgress.from_goal(context)
        self.source.progress = self.progress
        self.backend.goal_progress = self.progress
        visual = getattr(self.backend, "visual_runtime", None)
        if visual:
            visual.start_task()
        if hasattr(self.backend, "candidate_cancel"):
            self.backend.candidate_cancel = cancel
        self._begin_journal(context)
        results, history, attempted = [], [], set()
        self.review_seconds = 0
        deadline = time.monotonic() + 180
        for index in range(20):
            self._check(cancel)
            if time.monotonic() >= deadline + self.review_seconds:
                raise AutomationError(
                    "Goal time limit reached. Review the completed actions before continuing."
                )
            self.emit(
                {"status": "observing", "step": index + 1, "detail": "Inspecting available OS controls"}
            )

            def select_current():
                action, observation = self.select_current_goal(context, history, cancel, index)
                if action.kind != "goal_done":
                    binding = (self._marker(observation), action.kind, action.target_hwnd, repr(dict(action.args)))
                    if binding in attempted:
                        raise AutomationError("Repeated action in unchanged desktop state; stopping instead of repeating input.")
                return action, observation

            action, observation = self.prepare_current(index, cancel, select_current)
            self._check(cancel)
            if action.kind == "goal_done":
                if self.progress.completion_status() != "complete":
                    self.emit({"status": "partial", "remaining": list(self.progress.remaining),
                               "detail": "Original requirements remain unverified"})
                    raise AutomationError(
                        "Original requirements remain unverified: " + ", ".join(self.progress.remaining)
                    )
                if self.journal:
                    self.journal.complete(self.task_id, outcome=self.progress.proof())
                self.emit(
                    {
                        "status": "complete",
                        "detail": f"All {len(self.progress.requirements)} original requirements verified · {len(results)} operations",
                    }
                )
                return results
            binding = (self._marker(observation), action.kind, action.target_hwnd, repr(dict(action.args)))
            attempted.add(binding)
            self.emit({"status": "executing", "step": index + 1, "detail": action.description})
            # Free-form navigation is deliberately not retried automatically.
            result = self.execute_bound(action, index, cancel, retry=False)
            self._check(cancel)
            self.emit(
                {
                    "status": "verified" if result.verified else "unverified",
                    "step": index + 1,
                    "detail": result.detail,
                }
            )
            results.append(result)
            if not result.verified:
                raise AutomationError(
                    "Action not verified: " + result.detail + ". Goal stopped before further input."
                )
            self.progress.record(action, result, observation)
            history.append(
                {
                    "verified": True,
                    "kind": action.kind,
                    "description": action.description,
                    "args": dict(action.args),
                    "target_hwnd": action.target_hwnd,
                    "detail": result.detail,
                    "operation": result.operation,
                    "effect_verified": result.effect_verified,
                    "evidence_class": result.evidence_class,
                    "_foreground_before": observation.foreground,
                    "_control_ids_before": [list(c["runtime_id"]) for c in observation.controls if "runtime_id" in c],
                }
            )
        raise AutomationError(
            "Goal reached its 20-action limit. Review the completed actions before continuing."
        )

    def select_current_goal(self, context, history, cancel, index):
        from .jev import SelectionError

        observation = self.observe_ready_goal(context, history, cancel)
        self.progress.observe(observation, getattr(self.backend, "read_requirement", None))
        observation.task_progress = self.progress.public_state()
        if self.progress.completion_status() == "complete":
            from .models import Action

            self.source.completion_verified = True
            return Action("done", "goal_done", {}, "All original requirements have current evidence"), observation
        self.source.expand_controls = False
        candidates = self.timed("candidates", "goal", lambda: self.source.generate(context, observation, history))
        if not candidates:
            visual = self.discover_visual(context, observation, cancel)
            if visual:
                return visual, observation
            raise AutomationError("No safe OS action is available. Focus the target app or supply explicit text/path values.")
        if getattr(self.source, "completion_verified", False) or getattr(self.source, "completion_claimed", False):
            return candidates[0], observation
        required = getattr(self.source, "required_action", None)
        if required is not None and required in candidates:
            self.emit({"status": "direct", "step": index + 1,
                       "detail": "One exact application window must be focused before in-app discovery"})
            return required, observation
        planned = getattr(self.source, "requested_step", None)
        if planned is not None:
            from .capabilities import direct_action

            action = direct_action(planned, candidates)
            if action is not None:
                self.emit({"status": "direct", "step": index + 1,
                           "detail": "One current binding for the planned operation"})
                return action, observation
        self.emit({"status": "selecting", "step": index + 1, "detail": "Jev choosing from current OS actions"})
        for expanded in (False, True):
            try:
                action = self.timed("selection", "goal", lambda: self.selector.select_goal(
                    context.public_goal, observation, candidates, history, cancel))
                break
            except SelectionError as exc:
                if expanded or exc.reason not in ("no_match", "uncertain", "step_mismatch"):
                    if exc.reason in ("no_match", "uncertain"):
                        visual = self.discover_visual(context, observation, cancel)
                        if visual:
                            return visual, observation
                    raise
                self._check(cancel)
                self.emit({"status": "recovery", "step": index + 1,
                           "reason": exc.reason,
                           "detail": "Refreshing current UI and expanding choices once; no input replayed"})
                observation = self.observe_ready_goal(context, history, cancel)
                self.progress.observe(observation, getattr(self.backend, "read_requirement", None))
                observation.task_progress = self.progress.public_state()
                self.source.expand_controls = True
                candidates = self.timed("candidates", "goal", lambda: self.source.generate(context, observation, history))
                required = getattr(self.source, "required_action", None)
                if required is not None and required in candidates:
                    return required, observation
        self._check(cancel)
        if action.kind != "goal_done" and action not in candidates:
            raise AutomationError("Goal selector returned an action outside the current candidate set.")
        return action, observation

    def discover_visual(self, context, observation, cancel):
        visual = getattr(self.backend, "visual_runtime", None)
        if visual is None:
            return None
        return self.timed("visual_grounding", "goal", lambda: visual.discover(
            context, observation, self.progress, cancel))

    def _marker(self, observation):
        # Compare stable semantic UI state rather than churning pixel rects or provider IDs,
        # so ready Electron/Chrome/UIA windows settle in 2 scans instead of burning all 8 waits.
        controls = [
            (c.get("name"), c.get("type"), c.get("enabled"), c.get("selected"),
             c.get("checked"), c.get("expanded"), c.get("value"), c.get("current_page"))
            for c in observation.controls
        ]
        state_controls = [
            (c.get("name"), c.get("type"), c.get("checked"), c.get("selected"), c.get("value"))
            for c in observation.state_controls
        ]
        landmarks = [(c.get("name"), c.get("role"), c.get("heading_level")) for c in observation.landmarks]
        windows = [
            (w.get("hwnd"), w.get("pid"), w.get("class_name"), w.get("title"), w.get("folder_path"))
            for w in observation.windows
        ]
        return repr((observation.foreground, observation.title, windows, controls, state_controls,
                     landmarks, observation.browser))

    def observe_ready_goal(self, context, history, cancel):
        """Wait only on observed loading state; never repeat launch or UI input."""
        observe_goal = getattr(self.backend, "observe_goal", None)
        transition = bool(history and history[-1]["kind"] in (
            "open_app", "open_path", "focus_window", "restore_window", "click",
            "browser_click", "browser_result", "browse", "web_search", "keys",
            "invoke", "activate", "select", "expand", "collapse", "visual_click",
        ))
        previous_marker = None
        for delay in (0, 0.1, 0.2, 0.4, 0.8, 1.2, 1.5, 1.5):
            self._check(cancel)
            if delay and cancel.wait(delay):
                raise Cancelled("Cancelled while waiting for application controls.")
            observation = self.timed("observation", "goal", lambda: observe_goal(context) if observe_goal else self.backend.observe())
            self._check(cancel)
            ready = getattr(observation, "interaction_ready", None)
            if ready is None or not transition and ready:
                return observation
            if not ready:
                transition = True
            marker = self._marker(observation)
            if ready and marker == previous_marker:
                return observation
            previous_marker = marker if ready else None
            self.emit({"status": "readiness_wait", "kind": "goal",
                       "detail": "Waiting for application client controls to become ready and settle"})
        observation.notes.append("Client state did not settle within the bounded readiness wait.")
        return observation
