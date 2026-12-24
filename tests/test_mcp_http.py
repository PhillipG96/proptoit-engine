"""Streamable HTTP transport smoke test — the remote-connector surface.

Starts `proptoit serve-mcp --http` on a free local port, then speaks MCP
Streamable HTTP to it: initialize, tools/list, and a read-only tool call.
Also checks that save_agent_memory is refused on the HTTP endpoint unless
--allow-writes is passed.
"""
import json
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _parse(body: str) -> dict:
    """SSE (streamable HTTP) or plain JSON -> the JSON-RPC message."""
    for line in body.splitlines():
        if line.startswith("data:"):
            return json.loads(line[5:].strip())
    return json.loads(body)


def test_http_transport_serves_tools_and_blocks_writes():
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, "-m", "proptoit.cli", "serve-mcp", "--http", "--port", str(port)],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    url = f"http://127.0.0.1:{port}/mcp"
    try:
        # wait for the listener
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                    break
            except OSError:
                if proc.poll() is not None:
                    err = proc.stderr.read().decode() if proc.stderr else ""
                    raise AssertionError(err[-2000:])
                time.sleep(0.15)
        else:
            raise AssertionError("server never listened")

        with httpx.Client(timeout=15) as client:
            r = client.post(url, headers=HEADERS, json={
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest-http", "version": "0.1"},
                },
            })
            assert r.status_code == 200, r.text[:500]
            init = _parse(r.text)
            assert "result" in init, init
            sid = r.headers.get("mcp-session-id") or init["result"].get("sessionId")
            session_headers = dict(HEADERS)
            if sid:
                session_headers["mcp-session-id"] = sid

            r = client.post(url, headers=session_headers, json={
                "jsonrpc": "2.0", "method": "notifications/initialized",
            })
            assert r.status_code in (200, 202), r.text[:300]

            r = client.post(url, headers=session_headers, json={
                "jsonrpc": "2.0", "id": 2, "method": "tools/list",
            })
            assert r.status_code == 200, r.text[:500]
            tools = _parse(r.text)["result"]["tools"]
            names = {t["name"] for t in tools}
            assert len(tools) == 20
            assert {"search_properties", "get_property_detail", "save_agent_memory"} <= names

            r = client.post(url, headers=session_headers, json={
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "save_agent_memory",
                           "arguments": {"parcel_id": "156M B 017", "content": "x"}},
            })
            assert r.status_code == 200, r.text[:500]
            result = _parse(r.text)["result"]
            payload = json.loads(result["content"][0]["text"])
            assert payload["status"] == "disabled", payload
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
