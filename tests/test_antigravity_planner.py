import importlib
import importlib.util
import json
import subprocess
import sys
import threading

import pytest

from flowpilot.config import Config
from flowpilot.models import AutomationError, Cancelled


def module():
    assert importlib.util.find_spec("flowpilot.antigravity_planner"), "Antigravity planner connection is missing"
    return importlib.import_module("flowpilot.antigravity_planner")


@pytest.fixture
def cli(tmp_path):
    script = tmp_path / "owned_agy.py"
    script.write_text('''import json,os,sys
from pathlib import Path
def send(value): print(json.dumps(value),flush=True)
args=sys.argv
assert '--dangerously-skip-permissions' not in args
assert '--continue' not in args and '--conversation' not in args
assert not any(os.getenv(k) for k in ('TYPESAFE_API_KEY','JEV_API_KEY','TOKENHARBOR_API_KEY','GEMINI_API_KEY','GOOGLE_API_KEY'))
model='wrong-model' if os.getenv('OWNED_AGY_WRONG_MODEL') else 'gemini-3.8-flash-high'
send({'event':'init','conversation_id':'owned-conversation','init':{'model':model,'agent':'flowpilot-planner','tools':['run_command','finish']}})
turn=0
bad_envelope_sent=False
for line in sys.stdin:
    value=json.loads(line)
    turn+=1
    if not os.getenv('OWNED_AGY_NO_PROOF'):
        from flowpilot.antigravity_hook import session_start
        session_start({'conversationId':'owned-conversation'})
    prompt=json.loads(value['message']['content'])
    if prompt.get('probe'):
        reply={'tool':'flowpilot_progress','arguments':{}}
    elif os.getenv('OWNED_AGY_BAD_ARGUMENTS'):
        reply={'tool':'flowpilot_observe','arguments':{'app':'Owned unfamiliar app','query':'Alpha','session':'forged'}}
    else:
        initial=prompt.get('new_task')
        if initial:
            reply={'tool':'flowpilot_interpret','arguments':{'requirements':[
                {'id':'r0','kind':'open_app','expected':'Owned unfamiliar app','binding_json':'{}','persistent':False},
                {'id':'r1','kind':'visit','expected':'Alpha','binding_json':'{}','persistent':True}],
                'app':'Owned unfamiliar app','query':'Alpha'}}
        else:
            frame=prompt['feedback']['observation']['snapshot']
            reply={'tool':'flowpilot_choose_and_execute','arguments':{'snapshot':frame,'step':'Visit Alpha',
                'operations':[{'kind':'invoke','target':'c0','args_json':'{}'}],
                'requirement':'r1','outcome_json':'{"kind":"visit","expected":"Alpha"}'}}
    if os.getenv('OWNED_AGY_NATIVE_TOOL'):
        send({'event':'step_update','step_update':{'step_type':'tool','tool_name':'run_command','state':'ACTIVE'}})
    result={'conversation_id':'owned-conversation','status':'SUCCESS',
        'num_turns':turn*2 if os.getenv('OWNED_AGY_INTERNAL_TURNS') else turn,'response':json.dumps(reply)}
    if not os.getenv('OWNED_AGY_NO_STRUCTURED'): result['structured_output']=reply
    mode=os.getenv('OWNED_AGY_ENVELOPE_MODE','')
    if mode=='metadata':
        result['structured_output']={**reply,'toolAction':'owned_action','toolSummary':'Owned provider summary'}
        result['response']='Owned provider narration'
    if mode=='root_authority' and not prompt.get('probe'):
        result['structured_output']={**reply,'session':'forged'}
    if not prompt.get('probe') and mode:
        if mode=='empty_structured':
            result['structured_output']={}
        elif mode=='conflict':
            result['structured_output']={'tool':'flowpilot_progress','arguments':{}}
        elif mode=='always_bad' or (mode=='bad_once' and not bad_envelope_sent):
            result['structured_output']={'message':'Owned malformed response'}
            result['response']='Owned malformed response'
            bad_envelope_sent=True
    send({'event':'result','result':result})
''', encoding="utf-8")
    return [sys.executable, "-u", str(script)]


def test_provider_configuration_pins_requested_flash_high(monkeypatch):
    import dotenv

    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("FLOWPILOT_PLANNER_PROVIDER", "antigravity")
    config = Config.load()
    assert config.planner_provider == "antigravity"
    assert config.antigravity_model == "gemini-3.8-flash-high" and config.antigravity_effort == "high"


def test_primary_planner_gate_denies_native_tools_and_never_requests_approval():
    assert importlib.util.find_spec("flowpilot.antigravity_hook"), "Planner-role gate is missing"
    from flowpilot.antigravity_hook import tool_decision

    for tool in ("run_command", "write_to_file", "view_file", "browser_click_element", "call_mcp_tool",
                 "invoke_subagent", "schedule", "ask_permission", "unknown_future_tool"):
        assert tool_decision({"toolCall": {"name": tool}})["decision"] == "deny"
    assert tool_decision({"toolCall": {"name": "finish"}})["decision"] == "allow"
    assert tool_decision({})["decision"] == "deny"


def test_generated_startup_hook_runs_as_a_direct_handler_and_binds_conversation(tmp_path):
    client = module().AntigravityPlannerClient([sys.executable], workspace=tmp_path / "owned workspace")
    client.nonce = "owned-startup-proof"
    client._prepare()
    instructions = (client.workspace / ".agents" / "agents" / "flowpilot-planner.md").read_text(encoding="utf-8")
    assert "prose and JSON messages do not perform actions" not in instructions
    for tool in module().NATIVE_TOOLS:
        assert json.dumps(tool, separators=(",", ":")) in instructions
    hooks = json.loads((client.workspace / ".agents" / "hooks.json").read_text(encoding="utf-8"))
    role = hooks["flowpilot-planner-role"]
    start = role["SessionStart"][0]
    assert "hooks" not in start and start["type"] == "command"
    completed = subprocess.run(start["command"], input=json.dumps({"conversationId": "owned-conversation"}),
        text=True, capture_output=True, check=True, timeout=5, cwd=client.workspace)
    assert json.loads(completed.stdout) == {}
    assert json.loads(client.proof.read_text(encoding="utf-8")) == {
        "nonce": client.nonce, "conversation_id": "owned-conversation"}
    deny = role["PreToolUse"][0]["hooks"][0]
    completed = subprocess.run(deny["command"], input=json.dumps({"toolCall": {"name": "write_to_file"}}),
        text=True, capture_output=True, check=True, timeout=5, cwd=client.workspace)
    assert json.loads(completed.stdout)["decision"] == "deny"


def test_real_stream_protocol_reuses_warm_process_and_executes_only_through_owned_worker(cli, tmp_path, monkeypatch):
    from test_command_planner import owned_runtime

    from flowpilot.native_planner import NativeCommandPlanner

    for name in ("TYPESAFE_API_KEY", "JEV_API_KEY", "TOKENHARBOR_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.setenv(name, "private-fixture-do-not-inherit")
    client = module().AntigravityPlannerClient(cli, workspace=tmp_path / "workspace", timeout=4)
    runtime, backend, selector, events = owned_runtime()
    try:
        client.warmup(threading.Event())
        pid = client.pid
        for _ in range(2):
            backend.state.landmarks = []
            result = NativeCommandPlanner(runtime, client).run("Open Owned unfamiliar app and go to Alpha", threading.Event())
            assert result["status"] == "complete" and runtime.session is None
            assert client.pid == pid
        assert len(backend.executed) == len(selector.calls) == 2
        assert client.last_model == "gemini-3.8-flash-high"
        assert sum(event.get("status") == "native_tool_call" for event in events) == 4
        assert (client.workspace / ".agents" / "hooks.json").is_file()
    finally:
        client.close()
    assert client.pid is None


@pytest.mark.parametrize("flag,match", [("OWNED_AGY_WRONG_MODEL", "model"),
                                      ("OWNED_AGY_NO_PROOF", "gate"), ("OWNED_AGY_NATIVE_TOOL", "native tool")])
def test_unverified_provider_or_native_execution_stops_before_any_flowpilot_task(cli, tmp_path, monkeypatch, flag, match):
    monkeypatch.setenv(flag, "1")
    client = module().AntigravityPlannerClient(cli, workspace=tmp_path / "workspace", timeout=3)
    try:
        with pytest.raises(AutomationError, match=match):
            client.warmup(threading.Event())
        assert client.pid is None
    finally:
        client.close()


def test_cancelled_planning_does_not_start_an_agent(cli, tmp_path):
    client = module().AntigravityPlannerClient(cli, workspace=tmp_path / "workspace", timeout=3)
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(Cancelled):
        client.warmup(cancel)
    assert client.pid is None


def test_explicit_missing_cli_does_not_fall_back_to_codex_or_a_different_program(tmp_path):
    with pytest.raises(AutomationError, match="Antigravity CLI"):
        module().antigravity_command(str(tmp_path / "missing.exe"), runtime=tmp_path)


def test_dispatcher_routes_only_the_explicit_provider(tmp_path):
    from flowpilot.native_planner import CodexNativeDispatcher, native_dispatcher

    configured = Config(runtime=tmp_path, planner_provider="antigravity")
    assert isinstance(native_dispatcher(None, configured), module().AntigravityDispatcher)
    assert type(native_dispatcher(None, Config(planner_provider="codex"))) is CodexNativeDispatcher


def test_real_cli_json_text_and_monotonic_internal_turns_are_validated_locally(cli, tmp_path, monkeypatch):
    monkeypatch.setenv("OWNED_AGY_NO_STRUCTURED", "1")
    monkeypatch.setenv("OWNED_AGY_INTERNAL_TURNS", "1")
    client = module().AntigravityPlannerClient(cli, workspace=tmp_path / "workspace", timeout=3)
    try:
        client.warmup(threading.Event())
        assert client.ready and client.turn == 2
    finally:
        client.close()


def test_simple_wire_schema_still_rejects_extra_authority_before_execution(cli, tmp_path, monkeypatch):
    from test_command_planner import owned_runtime

    from flowpilot.native_planner import NativeCommandPlanner

    monkeypatch.setenv("OWNED_AGY_BAD_ARGUMENTS", "1")
    client = module().AntigravityPlannerClient(cli, workspace=tmp_path / "workspace", timeout=3)
    runtime, backend, selector, _ = owned_runtime()
    try:
        with pytest.raises(AutomationError, match="Repeated invalid native tool"):
            NativeCommandPlanner(runtime, client).run("Open Owned unfamiliar app and go to Alpha", threading.Event())
        assert not backend.executed and not selector.calls and runtime.session is None
    finally:
        client.close()


@pytest.mark.parametrize("mode", ["empty_structured", "bad_once", "metadata", "conflict", "root_authority"])
def test_bad_transport_envelope_recovers_without_replaying_gui_input(cli, tmp_path, monkeypatch, mode):
    from test_command_planner import owned_runtime

    from flowpilot.native_planner import NativeCommandPlanner

    monkeypatch.setenv("OWNED_AGY_ENVELOPE_MODE", mode)
    client = module().AntigravityPlannerClient(cli, workspace=tmp_path / "workspace", timeout=4)
    runtime, backend, selector, _ = owned_runtime()
    try:
        result = NativeCommandPlanner(runtime, client).run(
            "Open Owned unfamiliar app and go to Alpha", threading.Event())
        assert result["status"] == "complete" and not result["progress"]["remaining"]
        assert len(backend.executed) == len(selector.calls) == 1
        # A conflicting or forged second carrier never contributes executed fields.
        for action in backend.executed:
            assert "session" not in action.args
    finally:
        client.close()


@pytest.mark.parametrize("mode,match", [("always_bad", "format|structured|bounded")])
def test_malformed_or_conflicting_envelopes_cannot_dispatch(cli, tmp_path, monkeypatch, mode, match):
    from test_command_planner import owned_runtime

    from flowpilot.native_planner import NativeCommandPlanner

    monkeypatch.setenv("OWNED_AGY_ENVELOPE_MODE", mode)
    client = module().AntigravityPlannerClient(cli, workspace=tmp_path / "workspace", timeout=4)
    runtime, backend, selector, _ = owned_runtime()
    try:
        with pytest.raises(AutomationError, match=match):
            NativeCommandPlanner(runtime, client).run(
                "Open Owned unfamiliar app and go to Alpha", threading.Event())
        assert not backend.executed and not selector.calls
        assert client.turn <= 3  # Probe, malformed answer, at most one correction.
    finally:
        client.close()


def test_first_observation_is_seeded_locally_to_save_a_model_turn(tmp_path):
    from test_command_planner import owned_runtime

    from flowpilot.native_planner import FlowPilotToolSession

    mod = module()
    client = mod.AntigravityPlannerClient(["agy-fixture"], workspace=tmp_path, timeout=4)
    runtime, backend, _, _ = owned_runtime()
    control = FlowPilotToolSession(runtime, "Open Owned unfamiliar app and go to Alpha", threading.Event())
    control.start()
    try:
        state = {"original_goal": "goal", "installed_apps": [{"name": "Owned unfamiliar app", "kind": "exe"}]}
        seeded = client._seeded_feedback(state, control)
        assert seeded["initial_observation"]["snapshot"]
        assert "do not spend a turn calling flowpilot_observe" in seeded["note"]
        assert seeded["installed_apps"] == state["installed_apps"]
        assert not backend.executed
        # No relevant app means the state passes through untouched.
        assert client._seeded_feedback({"installed_apps": []}, control) == {"installed_apps": []}
    finally:
        control.close()


def test_prompt_reports_automation_error_when_stdin_breaks(tmp_path):
    from types import SimpleNamespace

    class BrokenStdin:
        def write(self, data):
            raise BrokenPipeError("pipe closed")

        def flush(self):
            pass

    client = module().AntigravityPlannerClient(["agy-fixture"], workspace=tmp_path, timeout=2)
    client.process = SimpleNamespace(stdin=BrokenStdin())
    with pytest.raises(AutomationError, match="connection was lost"):
        client._prompt({"task": "x"}, threading.Event())


def test_dispatcher_serializes_concurrent_warmup(tmp_path):
    from flowpilot.native_planner import CodexNativeDispatcher

    created = []
    active = 0
    max_concurrent = 0
    entered = threading.Event()

    class SlowClient:
        def __init__(self):
            created.append(self)

        def warmup(self, cancel):
            nonlocal active, max_concurrent
            active += 1
            max_concurrent = max(max_concurrent, active)
            entered.set()
            threading.Event().wait(0.05)
            active -= 1

        def close(self):
            pass

    dispatcher = CodexNativeDispatcher(None, Config(runtime=tmp_path), client_factory=lambda _cfg: SlowClient())
    t1 = threading.Thread(target=dispatcher.warmup, args=(threading.Event(),))
    t1.start()
    assert entered.wait(1.0)
    dispatcher.warmup(threading.Event())
    t1.join(timeout=2.0)
    assert len(created) == 1
    assert max_concurrent == 1


def test_prompt_reports_automation_error_when_process_is_none(tmp_path):
    client = module().AntigravityPlannerClient(["agy-fixture"], workspace=tmp_path, timeout=2)
    client.process = None
    with pytest.raises(AutomationError, match="connection was lost"):
        client._prompt({"task": "x"}, threading.Event())


def test_dispatcher_run_cancels_promptly_while_waiting_on_slow_warmup(tmp_path):
    import time

    from flowpilot.native_planner import CodexNativeDispatcher

    entered = threading.Event()
    release = threading.Event()

    class HungWarmupClient:
        def warmup(self, cancel):
            entered.set()
            release.wait(timeout=5.0)

        def close(self):
            release.set()

    dispatcher = CodexNativeDispatcher(None, Config(runtime=tmp_path), client_factory=lambda _cfg: HungWarmupClient())
    t1 = threading.Thread(target=dispatcher.warmup, args=(threading.Event(),))
    t1.start()
    try:
        assert entered.wait(1.0)
        cancel = threading.Event()
        threading.Timer(0.08, cancel.set).start()
        started = time.perf_counter()
        with pytest.raises(Cancelled):
            dispatcher.run("open notepad", cancel)
        elapsed = time.perf_counter() - started
        assert elapsed < 1.0
    finally:
        release.set()
        t1.join(timeout=2.0)


def test_dispatcher_close_does_not_block_behind_hung_warmup(tmp_path):
    import time

    from flowpilot.native_planner import CodexNativeDispatcher

    entered = threading.Event()
    closed = threading.Event()

    class HungWarmupClient:
        def warmup(self, cancel):
            entered.set()
            while not cancel.is_set() and not closed.is_set():
                threading.Event().wait(0.02)

        def close(self):
            closed.set()

    dispatcher = CodexNativeDispatcher(None, Config(runtime=tmp_path), client_factory=lambda _cfg: HungWarmupClient())
    t1 = threading.Thread(target=dispatcher.warmup, args=(threading.Event(),))
    t1.start()
    try:
        assert entered.wait(1.0)
        started = time.perf_counter()
        dispatcher.close()
        elapsed = time.perf_counter() - started
        assert elapsed < 1.0
        assert closed.is_set()
    finally:
        closed.set()
        t1.join(timeout=2.0)
