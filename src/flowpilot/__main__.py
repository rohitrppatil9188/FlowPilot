import argparse
import importlib.util
import json
import os
import platform
import threading
from dataclasses import replace

from .commands import direct_prefix, prepare_command, resolve_command
from .config import Config
from .models import Action, Observation, Plan
from .policy import review_arguments


def diagnose(config, live=False):
    checks = {
        "platform": platform.platform(),
        "python": platform.python_version(),
        "selector": config.selector,
        "jev_key_configured": bool(config.api_key),
        "planner_key_configured": bool(config.planner_key),
        "planner_enabled": config.planner_enabled,
        "modules": {
            m: bool(importlib.util.find_spec(m))
            for m in ("tkinter", "pywinauto", "win32api", "playwright", "pytesseract", "pycaw", "httpx")
        },
        "project_exists": os.path.isdir(config.project),
        "write_roots": [str(p) for p in config.file_roots],
    }
    from .navigation import local_drives
    from .vision import Vision

    checks["available_drives"] = list(local_drives())
    checks["ocr_available"] = Vision(config.tesseract).available
    checks["planner_provider"] = "none" if config.browser_only else config.planner_provider
    checks["planner_authentication"] = "not checked"
    if not config.browser_only and config.planner_provider in ("codex", "antigravity"):
        from .models import AutomationError

        try:
            if config.planner_provider == "codex":
                from .codex_rpc import codex_command

                codex_command(config.codex_executable)
                checks["planner_setup"] = "Executable found. Check your account with codex login status."
            else:
                from .antigravity_planner import antigravity_command

                antigravity_command(config.antigravity_executable, runtime=config.runtime)
                checks["planner_setup"] = "Executable found. Run agy interactively to verify sign-in/model access."
            checks["planner_executable_found"] = True
        except AutomationError as exc:
            checks["planner_executable_found"] = False
            checks["planner_setup"] = str(exc)
    if live:
        from .jev import JevSelector

        selector = JevSelector(config.api_key, config.model, config.confidence)
        try:
            selector.select(
                "wait zero seconds",
                Observation(notes=["Connectivity test, no desktop actions"]),
                [Action("probe", "wait", {"seconds": 0}, "Wait zero seconds (harmless connectivity test)")],
                threading.Event(),
            )
            checks["jev_live"] = "Authenticated Choice response validated"
            checks["jev_resolved_model"] = selector.last_model
        except Exception as exc:
            message = str(exc)
            if config.api_key:
                message = message.replace(config.api_key, "[redacted]")
            checks["jev_live"] = message
        finally:
            selector.close()
    return checks


def main():
    from .platform import enable_dpi_awareness

    enable_dpi_awareness()
    parser = argparse.ArgumentParser(
        description="FlowPilot: Wispr Flow text to Jev to verified Windows actions"
    )
    parser.add_argument("--diagnose", action="store_true", help="Read-only configuration/library diagnostics")
    parser.add_argument(
        "--live-jev", action="store_true", help="Make a harmless authenticated Jev connectivity request"
    )
    parser.add_argument(
        "--plan", metavar="COMMAND", help="Parse a command without any desktop action or Jev request"
    )
    parser.add_argument(
        "--command",
        metavar="COMMAND",
        help="Execute from terminal; sensitive actions require typed confirmation",
    )
    parser.add_argument("--resume-task", metavar="UUID", help="Resume only the exact supplied --command after fresh postcondition checks")
    parser.add_argument("--planner-bridge", action="store_true", help="Enable the owner-authenticated local planner connection in the visible GUI")
    parser.add_argument("--planner", choices=("codex", "antigravity", "tokenharbor", "none"),
                        help="Choose the planner for this FlowPilot instance without editing credentials")
    parser.add_argument("--browser-only", action="store_true", help="Use Jev directly for Chrome tasks without a desktop planner")
    args = parser.parse_args()
    if args.resume_task and not args.command:
        parser.error("--resume-task requires the exact earlier --command")
    if args.plan:
        plan = prepare_command(args.plan)
        if isinstance(plan, Plan):
            print(json.dumps([{"kind": s.kind, "args": dict(s.args)} for s in plan.steps], indent=2))
        else:
            print(
                json.dumps(
                    {"mode": "desktop goal", "goal": plan.public_goal, "local_payloads": len(plan.payloads)},
                    indent=2,
                )
            )
        return
    config = Config.load()
    if args.planner:
        config = replace(
            config,
            planner_provider=args.planner,
            **({"planner_enabled": False} if args.planner == "none" else {}),
        )
    if args.browser_only:
        config = replace(config, browser_only=True, planner_provider="none", planner_enabled=False)
    if args.diagnose or args.live_jev:
        print(json.dumps(diagnose(config, args.live_jev), indent=2))
        return
    if args.command:
        import pythoncom

        pythoncom.CoInitialize()
        from .backend import WindowsBackend
        from .engine import Engine, GoalRunner
        from .jev import DeterministicSelector, JevSelector

        backend = WindowsBackend(config)
        planner = None
        if not config.browser_only and (config.planner_provider == "tokenharbor" or
                config.planner_provider == "none" and config.planner_enabled):
            from .planning import TokenHarborPlanner

            planner = TokenHarborPlanner(config.planner_key, config.planner_model)
        selector = (
            JevSelector(config.api_key, config.model, config.confidence)
            if config.selector == "jev"
            else DeterministicSelector()
        )

        def confirm(action, reason):
            print(reason + "\n" + action.description + "\n" + json.dumps(review_arguments(action), ensure_ascii=False))
            return input("Type YES to approve this exact action: ") == "YES"

        codex = None
        try:
            from .browser_agent import JevBrowserRunner

            browser_runner = JevBrowserRunner(
                backend.browser, selector, confirm=confirm,
                require_approval=config.require_approval, emit=lambda e: print(json.dumps(e)),
                search_template=config.browser_search_template,
            )
            if not args.resume_task and browser_runner.accepts(
                args.command,
                browser_only=config.browser_only,
                native_preferred=getattr(backend, "browser_mode", "auto") == "native",
            ):
                browser_runner.run(args.command, threading.Event())
                return
            command = resolve_command(
                prepare_command(args.command),
                backend.apps,
                subfolder_resolver=getattr(backend, "_resolve_explorer_subfolder", None),
            )
            if not isinstance(command, Plan) and config.planner_provider in ("codex", "antigravity"):
                from .native_planner import native_dispatcher
                from .planner_runtime import PlannerRuntime

                if args.resume_task:
                    raise RuntimeError("Cross-run resume requires an exact precise command.")
                def emit(event):
                    print(json.dumps(event))
                prefix = direct_prefix(command, backend.apps)
                if prefix is not None:
                    Engine(backend, selector, confirm, emit,
                           require_approval=config.require_approval).run(prefix, threading.Event())
                    emit({"status": "direct_prefix", "detail": "Ran " + str(len(prefix.steps))
                          + " exact leading step(s) locally; the planner continues the rest"})
                codex = native_dispatcher(PlannerRuntime(backend, selector, confirm, emit,
                    require_approval=config.require_approval), config)
                codex.run(command.command, threading.Event())
                return
            runner = Engine if isinstance(command, Plan) else GoalRunner
            from .goals import GoalCandidates

            kwargs = {} if isinstance(command, Plan) else {"source": GoalCandidates(backend, planner)}
            executor = runner(backend, selector, confirm, lambda event: print(json.dumps(event)),
                              require_approval=config.require_approval, **kwargs)
            if args.resume_task:
                if not isinstance(command, Plan):
                    raise RuntimeError("Cross-run resume requires an exact precise command.")
                executor.run(command, threading.Event(), resume_task_id=args.resume_task)
            else:
                executor.run(command, threading.Event())
        except KeyboardInterrupt:
            print("Interrupted. Completed actions are not rolled back.")
        finally:
            backend.close()
            selector.close()
            if planner:
                planner.close()
            if codex:
                codex.close()
            pythoncom.CoUninitialize()
        return
    from .instance import DesktopInstance
    from .ui import launch

    selected_provider = "jev-browser" if config.browser_only else config.planner_provider
    with DesktopInstance(state_path=config.runtime / "instance.json", planner_provider=selected_provider) as instance:
        if not instance.primary:
            mismatch = instance.planner_mismatch("jev-browser" if config.browser_only else args.planner)
            if mismatch:
                import ctypes

                ctypes.windll.user32.MessageBoxW(None, mismatch, "FlowPilot · Planner selection", 0x40)
                return
            if not instance.activate():
                raise RuntimeError("FlowPilot is already starting. Wait a moment and press Ctrl+Alt+Space.")
            return
        launch(config, planner_bridge=args.planner_bridge)


if __name__ == "__main__":
    main()
