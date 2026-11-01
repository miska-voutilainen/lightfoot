"""xAI's Grok Build: its profile, launcher and requests, with shapes taken from xai-org/grok-build."""

import json

import httpx
import pytest
from conftest import big_output, lift_budgets
from starlette.testclient import TestClient
from test_responses import OpenAIUpstream, reasoning, user

from lightfoot import launch, providers
from lightfoot.profiles import GROK_BUILD, for_client
from lightfoot.server import Proxy, build_app
from lightfoot.store import Launch, Store


def test_profile_kinds_and_paths():
    # Live tool names from xai-grok-tools/src/types/claude_alias.rs; inputs from implementations/grok_build.
    assert GROK_BUILD.kind("read_file", {"target_file": "src/a.rs"}) == "read"
    assert GROK_BUILD.kind("search_replace", {}) == GROK_BUILD.kind("write", {}) == "edit"
    assert GROK_BUILD.kind("grep", {}) == GROK_BUILD.kind("list_dir", {}) == "search"
    assert GROK_BUILD.kind("run_terminal_command", {}) == GROK_BUILD.kind("run_terminal_cmd", {}) == "shell"
    assert GROK_BUILD.kind("spawn_subagent", {}) == "subagent"
    assert GROK_BUILD.kind("web_fetch", {}) == "other"
    assert GROK_BUILD.path("read_file", {"target_file": "src/a.rs"}) == "src/a.rs"
    assert GROK_BUILD.path("search_replace", {"file_path": "src/b.rs"}) == "src/b.rs"
    assert GROK_BUILD.path("grep", {"pattern": "x"}) is None
    assert GROK_BUILD.search_text("list_dir", {"target_directory": "src"}) == "src"
    assert GROK_BUILD.search_text("grep", {"pattern": "fn main"}) == "fn main"
    assert GROK_BUILD.command("run_terminal_command", {"command": "cargo test"}) == "cargo test"


def test_reads_have_no_span():
    # Only the first and every 10th line are numbered, so the last anchor can be up to nine lines
    # short of the real end; a span from it could mark a wider earlier read as superseded.
    assert GROK_BUILD.read_span("1→a\nb\nc\n10→j\nk\nl\n") is None


def test_the_launch_picks_the_profile():
    assert for_client("responses", "anything", "grok") is GROK_BUILD


def test_xai_is_the_provider():
    assert providers.for_request("responses", "https://api.x.ai") is providers.XAI


def test_xai_upstream_strips_v1(monkeypatch, cfg):
    monkeypatch.setenv("GROK_MODELS_BASE_URL", "https://gateway.example/coding-agent/v1/")
    assert launch.resolve_xai_upstream(8787, cfg) == "https://gateway.example/coding-agent"
    monkeypatch.setenv("GROK_MODELS_BASE_URL", "http://127.0.0.1:8787/l/abc/v1")  # ours: ignored
    assert launch.resolve_xai_upstream(8787, cfg) == "https://api.x.ai"
    monkeypatch.delenv("GROK_MODELS_BASE_URL")
    assert launch.resolve_xai_upstream(8787, cfg) == "https://api.x.ai"


def test_live_requires_experimental(monkeypatch):
    monkeypatch.setattr(launch, "find_grok", lambda: "grok")
    with pytest.raises(RuntimeError, match="--live --experimental"):
        launch.run_grok([], mode="live", experimental=False)


def test_requires_an_api_key(monkeypatch):
    monkeypatch.setattr(launch, "find_grok", lambda: "grok")
    for var in launch.GROK_KEY_VARS:
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(RuntimeError, match="XAI_API_KEY"):
        launch.run_grok([])


def test_run_grok_routes_through_its_launch(tmp_path, monkeypatch, lightfoot_home):
    from lightfoot import __version__

    started = {}
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GROK_MODELS_BASE_URL", raising=False)
    monkeypatch.setenv("GROK_CODE_XAI_API_KEY", "xai-test")  # the legacy name is accepted too
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    monkeypatch.setattr(launch, "find_grok", lambda: "/bin/grok")
    monkeypatch.setattr(launch, "start_daemon", lambda port: {"version": __version__})
    monkeypatch.setattr(launch, "run_child", lambda cmd, env, port=None: started.update(cmd=cmd, env=env) or 0)
    assert launch.run_grok(["-m", "grok-4.6"]) == 0
    assert started["cmd"] == ["/bin/grok", "-m", "grok-4.6"]
    url = started["env"]["GROK_MODELS_BASE_URL"]
    assert url.startswith("http://127.0.0.1:") and url.endswith("/v1")
    store = Store()
    try:
        made = store.get_launch(url.split("/l/")[1].split("/")[0])
    finally:
        store.close()
    assert (made.agent, made.mode, made.upstream, made.experimental) == ("grok", "shadow", "https://api.x.ai", False)


# --- requests --------------------------------------------------------------------


def grok_call(cid, command):
    args = json.dumps({"command": command, "description": "Run the tests"})
    return {"type": "function_call", "name": "run_terminal_command", "arguments": args, "call_id": cid}


def grok_request(items):
    # Grok Build's sampler sends the full history each turn: no previous_response_id, encrypted reasoning included.
    return {
        "model": "grok-4.6",
        "input": items,
        "tools": [{"type": "function", "name": n} for n in ("run_terminal_command", "read_file", "grep")],
        "stream": True,
        "include": ["reasoning.encrypted_content", "no_inline_citations"],
    }


@pytest.fixture
def grok_client(store, tmp_path):
    upstream = OpenAIUpstream()
    proxy = Proxy(store, port=8787, transport=httpx.ASGITransport(app=upstream.app()))
    project = str(lift_budgets(tmp_path / "proj"))
    store.put_launch(Launch("grok-exp", project, "live", "http://xai", None, None, agent="grok", experimental=True))
    with TestClient(build_app(proxy), base_url="http://127.0.0.1:8787") as client:
        yield client, upstream


def test_tool_output_is_condensed_and_reasoning_untouched(grok_client, store):
    client, upstream = grok_client
    items = [
        user("run the tests"),
        reasoning(1),
        grok_call("call_1", "cargo test"),
        {"type": "function_call_output", "call_id": "call_1", "output": big_output()},
    ]
    raw = json.dumps(grok_request(items)).encode()
    headers = {"authorization": "Bearer xai-test", "content-type": "application/json"}
    r = client.post("/l/grok-exp/v1/responses", content=raw, headers=headers)
    assert r.status_code == 200
    url, body = upstream.seen[-1]
    sent = json.loads(body)
    assert url == "http://xai/v1/responses"
    assert "[lightfoot: output trimmed" in sent["input"][3]["output"]
    assert sent["input"][:3] == items[:3]  # the reasoning item and the call are byte-for-byte the same
    row = store.query("SELECT * FROM ledger ORDER BY id DESC LIMIT 1")[0]
    assert (row["mode"], row["agent"]) == ("live", "grok-build")
