"""No test calls the Claude API: the dry run stops before it, and the loop test fakes it."""

import asyncio
import json
import os
import subprocess
import sys
from contextlib import AsyncExitStack
from pathlib import Path

import httpx2
import pytest
from anthropic import AsyncAnthropic

import triage

ROOT = Path(__file__).parent.parent
needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="DATABASE_URL not set")


def run_cli(*args, env=None):
    return subprocess.run(
        [sys.executable, str(ROOT / "triage.py"), "orders failing", *args],
        capture_output=True, text=True, timeout=120, env=env,
    )


@needs_db
def test_dry_run_lists_tools():
    result = run_cli("--dry-run")
    assert result.returncode == 0, result.stderr
    for name in ("list_tables", "describe_table", "query", "explain"):
        assert f"{name}:" in result.stdout
    assert "create_issue" not in result.stdout


def test_dry_run_without_any_server_fails():
    env = {k: v for k, v in os.environ.items() if k not in ("DATABASE_URL", "GITHUB_TOKEN")}
    result = run_cli("--dry-run", env=env)
    assert result.returncode == 1
    assert "No MCP tools available" in result.stderr


def write_config(tmp_path, *names):
    server = {"command": "uv", "args": ["run", "--directory", str(ROOT.parent / "postgres-mcp"), "server.py"],
              "env": ["DATABASE_URL"]}
    path = tmp_path / "servers.json"
    path.write_text(json.dumps({"servers": [{"name": n, **server} for n in names]}))
    return path


@needs_db
def test_tool_name_collision(tmp_path):
    result = run_cli("--dry-run", "--config", str(write_config(tmp_path, "a", "b")))
    assert result.returncode == 1
    assert "Tool name collision" in result.stderr


@needs_db
def test_server_that_fails_to_start_is_skipped(tmp_path):
    config = write_config(tmp_path, "good")
    servers = json.loads(config.read_text())["servers"]
    servers.insert(0, {"name": "broken", "command": sys.executable, "args": ["-c", "raise SystemExit(1)"]})
    config.write_text(json.dumps({"servers": servers}))
    result = run_cli("--dry-run", "--config", str(config))
    assert result.returncode == 0, result.stderr
    assert "[broken] failed to start" in result.stderr


@needs_db
def test_tool_loop_with_faked_api(tmp_path, capsys):
    """The model is faked over a mock transport; the MCP tool call is real."""
    requests = []

    def reply(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            stop, content = "tool_use", [{"type": "tool_use", "id": "toolu_1", "name": "list_schemas", "input": {}}]
        else:
            stop, content = "end_turn", [{"type": "text", "text": "## Summary\nfake report"}]
        return httpx2.Response(200, json={
            "id": f"msg_{len(requests)}", "type": "message", "role": "assistant", "model": triage.MODEL,
            "content": content, "stop_reason": stop, "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 5},
        })

    async def go():
        client = AsyncAnthropic(
            api_key="fake", base_url="http://fake.invalid",
            http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(reply)),
        )
        async with AsyncExitStack() as stack:
            tools, _ = await triage.connect_servers(write_config(tmp_path, "postgres"), stack)
            return await triage.investigate(client, tools, "task", tmp_path / "report.md")

    assert asyncio.run(go()) == triage.EXIT_OK
    tool_result = requests[1]["messages"][-1]["content"][0]
    assert tool_result["type"] == "tool_result" and not tool_result.get("is_error")
    assert "public" in json.dumps(tool_result["content"])
    assert requests[0]["fallbacks"] == "default"
    assert "fake report" in (tmp_path / "report.md").read_text()
    assert "Tokens: 20 input, 10 output" in capsys.readouterr().err
