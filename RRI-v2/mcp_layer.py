"""
MCP-style tool layer (PILOT: a SIMULATED Rubrik MCP server over synthetic data).

The agent talks to any backend that offers this interface:

    backend.name               display name of the server
    backend.schemas()          tool schemas for the model (Ollama / OpenAI function format)
    backend.list_tools()       MCP-format tool descriptors  [{name, description, inputSchema}]
    backend.call(name, args)   -> (result_dict, meta)
                               meta = {id, ms, is_error, request, response_chars, response_preview}

`request` has the shape of an MCP `tools/call` JSON-RPC message, so the demo trace looks like a real
MCP session. To go to production, write a backend with the same four members that forwards to the
real Rubrik MCP server (using the official MCP client SDK) and pass it to run_agent(backend=...).
Nothing else in the agent, the guardrails, the memory or the cost panel has to change.
"""
from __future__ import annotations

import json
import time

import tools


class SyntheticRubrikMcp:
    name = "rubrik-rsc (simulated MCP server, synthetic data)"

    def __init__(self) -> None:
        self._id = 0

    def schemas(self) -> list[dict]:
        return tools.TOOL_SCHEMAS

    def list_tools(self) -> list[dict]:
        return [{"name": t["function"]["name"], "description": t["function"]["description"],
                 "inputSchema": t["function"]["parameters"]} for t in tools.TOOL_SCHEMAS]

    def call(self, name: str, args: dict) -> tuple[dict, dict]:
        self._id += 1
        t0 = time.time()
        res = tools.run_tool(name, args)
        ms = int((time.time() - t0) * 1000)
        text = json.dumps(res, default=str, separators=(",", ":"))
        meta = {
            "id": self._id, "ms": ms, "is_error": "error" in res, "response_chars": len(text),
            "request": {"jsonrpc": "2.0", "id": self._id, "method": "tools/call",
                        "params": {"name": name, "arguments": args}},
            "response_preview": text[:1500],
        }
        return res, meta
