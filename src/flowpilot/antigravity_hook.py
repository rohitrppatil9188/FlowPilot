"""Antigravity's documented local hooks keep its native tools out of execution."""

import argparse
import json
import os
import sys
from pathlib import Path


def session_start(payload, *, proof=None, nonce=None):
    proof = proof or os.getenv("FLOWPILOT_AGY_PROOF")
    nonce = nonce or os.getenv("FLOWPILOT_AGY_NONCE")
    identity = payload.get("conversationId")
    if proof and nonce and isinstance(identity, str) and identity:
        path = Path(proof)
        temporary = path.with_suffix(".new")
        temporary.write_text(json.dumps({"nonce": nonce, "conversation_id": identity}), encoding="utf-8")
        temporary.replace(path)
    return {}


def tool_decision(payload):
    tool = payload.get("toolCall", {})
    return {"decision": "allow" if isinstance(tool, dict) and tool.get("name") == "finish" else "deny",
            "reason": "FlowPilot owns execution. Return a structured FlowPilot tool request instead."}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("start", "tool"))
    parser.add_argument("--proof")
    parser.add_argument("--nonce")
    args = parser.parse_args()
    try:
        payload = json.loads(sys.stdin.read(262145))
        if not isinstance(payload, dict):
            raise ValueError()
        result = (session_start(payload, proof=args.proof, nonce=args.nonce) if args.mode == "start"
                  else tool_decision(payload))
    except (ValueError, OSError, TypeError):
        result = {"decision": "deny", "reason": "FlowPilot planner gate could not validate this native tool."}
    print(json.dumps(result))


if __name__ == "__main__":
    main()
