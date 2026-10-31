import importlib
import importlib.util
import json
import os
import sys
import threading
import time

import pytest

from flowpilot.models import AutomationError, Cancelled


@pytest.fixture
def rpc_type():
    assert importlib.util.find_spec("flowpilot.codex_rpc") is not None, "Persistent Codex transport is missing"
    return importlib.import_module("flowpilot.codex_rpc").CodexRPC


@pytest.fixture
def server(tmp_path):
    script = tmp_path / "owned_protocol_server.py"
    script.write_text('''import json, sys, time
for line in sys.stdin:
    req = json.loads(line)
    if "id" not in req:
        continue
    method = req.get("method")
    if method == "hang":
        time.sleep(30)
    elif method == "malformed":
        print("not json", flush=True)
    elif method == "oversized":
        print("x" * 100000, flush=True)
    elif method == "tool":
        print(json.dumps({"id": "tool-call", "method": "item/tool/call", "params": {"tool": "shell"}}), flush=True)
        denied = json.loads(sys.stdin.readline())
        print(json.dumps({"id": req["id"], "result": denied}), flush=True)
    elif method == "spawn":
        import subprocess
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print(json.dumps({"id": req["id"], "result": {"child": child.pid}}), flush=True)
    elif method in ("native", "native_changed"):
        params={"threadId":"owned-thread","turnId":"turn1","callId":"owned-call","tool":"flowpilot_observe","arguments":{"app":"Owned"}}
        answers=[]
        for index in range(2):
            if method == "native_changed" and index:
                params["arguments"]={"app":"Different"}
            print(json.dumps({"id":"native"+str(index),"method":"item/tool/call","params":params}),flush=True)
            answers.append(json.loads(sys.stdin.readline()))
        print(json.dumps({"id":req["id"],"result":{"answers":answers}}),flush=True)
    else:
        if method == "initialize":
            result = {"userAgent": "owned-test-server"}
        else:
            print(json.dumps({"method": "owned/progress", "params": {"stage": "ready"}}), flush=True)
            result = {"echo": req.get("params"), "method": method}
        print(json.dumps({"id": req["id"], "result": result}), flush=True)
''', encoding="utf-8")
    return [sys.executable, "-u", str(script)]


def test_owned_transport_reuses_one_process_and_ignores_progress(rpc_type, server, tmp_path):
    with rpc_type(server, cwd=tmp_path, timeout=2) as rpc:
        assert rpc.request("first", {"value": 7}, threading.Event()) == {"echo": {"value": 7}, "method": "first"}
        pid = rpc.pid
        assert rpc.request("second", {"value": 9}, threading.Event())["echo"] == {"value": 9}
        assert rpc.pid == pid
    assert rpc.pid is None


def test_owned_transport_deadline_stops_its_child(rpc_type, server, tmp_path):
    rpc = rpc_type(server, cwd=tmp_path, timeout=2)
    rpc.request("ready", {}, threading.Event())
    started = time.monotonic()
    with pytest.raises(AutomationError, match="deadline|timed out"):
        rpc.request("hang", {}, threading.Event(), timeout=.15)
    assert time.monotonic() - started < 3
    assert rpc.pid is None


def test_cancel_during_read_prevents_subsequent_response(rpc_type, server, tmp_path):
    rpc = rpc_type(server, cwd=tmp_path, timeout=2)
    rpc.request("ready", {}, threading.Event())
    cancel = threading.Event()
    timer = threading.Timer(.1, cancel.set)
    timer.start()
    try:
        with pytest.raises(Cancelled):
            rpc.request("hang", {}, cancel)
        assert rpc.pid is None
    finally:
        timer.cancel()
        rpc.close()


@pytest.mark.parametrize("operation", ["malformed", "oversized"])
def test_invalid_protocol_is_bounded_and_revokes_child(rpc_type, server, tmp_path, operation):
    rpc = rpc_type(server, cwd=tmp_path, timeout=2, max_bytes=65536)
    with pytest.raises(AutomationError, match="protocol|JSON|large|message"):
        rpc.request(operation, {}, threading.Event())
    assert rpc.pid is None


def test_server_side_tool_request_is_refused_not_executed(rpc_type, server, tmp_path):
    with rpc_type(server, cwd=tmp_path, timeout=2) as rpc:
        with pytest.raises(AutomationError, match="tool|request|planner-only"):
            rpc.request("tool", {}, threading.Event())
        assert rpc.pid is None


def test_native_callback_is_opt_in_scoped_and_duplicate_call_is_not_reexecuted(rpc_type, server, tmp_path):
    with rpc_type(server, cwd=tmp_path, timeout=2) as rpc:
        rpc.request("ready", {}, threading.Event())
        calls = []
        def handler(tool, arguments, cancel):
            calls.append((tool, arguments, threading.get_ident()))
            return {"status": "observed"}
        assert hasattr(rpc, "bind_tools"), "Native tool callback registration is missing"
        rpc.bind_tools("owned-thread", {"flowpilot_observe"}, handler)
        rpc.tool_turn = "turn1"
        reply = rpc.request("native", {}, threading.Event())
        assert len(calls) == 1 and calls[0][2] == threading.get_ident()
        assert all(r["result"]["success"] for r in reply["answers"])


@pytest.mark.parametrize("thread,names,turn", [
    ("wrong-thread", {"flowpilot_observe"}, "turn1"),
    ("owned-thread", {"flowpilot_other"}, "turn1"),
    ("owned-thread", {"flowpilot_observe"}, "wrong-turn"),
])
def test_native_tool_calls_cannot_escape_registered_scope(rpc_type, server, tmp_path, thread, names, turn):
    with rpc_type(server, cwd=tmp_path, timeout=2) as rpc:
        rpc.request("ready", {}, threading.Event())
        calls = []
        rpc.bind_tools(thread, names, lambda *args: calls.append(True) or {"status": "observed"})
        rpc.tool_turn = turn
        with pytest.raises(AutomationError, match="scope|registered"):
            rpc.request("native", {}, threading.Event())
        assert not calls and rpc.pid is None


def test_changed_duplicate_call_id_stops_without_second_dispatch(rpc_type, server, tmp_path):
    with rpc_type(server, cwd=tmp_path, timeout=2) as rpc:
        rpc.request("ready", {}, threading.Event())
        calls = []
        rpc.bind_tools("owned-thread", {"flowpilot_observe"}, lambda *args: calls.append(True) or {"status": "observed"})
        rpc.tool_turn = "turn1"
        with pytest.raises(AutomationError, match="identity|reused"):
            rpc.request("native_changed", {}, threading.Event())
        assert len(calls) == 1


def test_parameters_must_be_bounded_json_before_starting(rpc_type, server, tmp_path):
    rpc = rpc_type(server, cwd=tmp_path, timeout=2)
    with pytest.raises(AutomationError, match="JSON|finite|protocol"):
        rpc.request("unsafe", {"number": float("nan")}, threading.Event())
    assert rpc.pid is None


def test_planner_restrictions_disable_actuators_and_ambient_connectors(rpc_type):
    settings = importlib.import_module("flowpilot.codex_rpc").PLANNER_CONFIG
    for feature in ("shell_tool", "unified_exec", "computer_use", "code_mode", "multi_agent", "apps", "plugins"):
        assert settings["features"][feature] is False
    assert settings["mcp_servers"] == {}
    assert settings["web_search"] == "disabled"
    assert settings["project_doc_max_bytes"] == 0
    assert "auth" not in json.dumps(settings).lower()


@pytest.mark.skipif(os.name != "nt", reason="Windows owned process lifetime")
def test_closing_transport_also_ends_its_owned_descendant(rpc_type, server, tmp_path):
    import psutil

    rpc = rpc_type(server, cwd=tmp_path, timeout=2)
    child = None
    try:
        identity = rpc.request("spawn", {}, threading.Event())["child"]
        child = psutil.Process(identity)
        assert child in psutil.Process(rpc.pid).children(recursive=True)
        rpc.close()
        _, alive = psutil.wait_procs([child], timeout=2)
        assert not alive, "Owned planner descendant outlived its transport"
    finally:
        rpc.close()
        if child and child.is_running():
            child.terminate()
            child.wait(timeout=2)
