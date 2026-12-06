"""Run a short, isolated PicoClaw ARM64 pilot against the board's existing Qwen."""

import argparse
import http.client
import http.server
import json
import os
import pathlib
import resource
import socket
import socketserver
import struct
import subprocess
import sys
import tempfile
import threading
import time


MODEL = "qwen-local"
MODEL_PORT = 18096
UNIT = "yijian-picoclaw-pilot.service"
BRIDGE = "/run/yijian-pico-bridge/model.sock"
MAX_BODY = 128 * 1024
TOOL_PREFIX = "mcp_wardrobe_"
TOOL_NAMES = ("list_items", "get_item", "suggest_look")
ALLOWED_TOOLS = {TOOL_PREFIX + name for name in TOOL_NAMES}
CASES = {
    "chat": ("请用中文回答，内容只有这四个字：衣见就绪", None),
    "list": ("请调用衣橱工具，查目前可穿的上衣（category=top），并告诉我名称。", "list_items"),
    "item": ("请调用衣橱工具，查询编号 pnt-58 的衣服，并告诉我它的颜色。", "get_item"),
    "look": ("请使用搭配工具，以 jkt-17 为主件，场合是商务见面，告诉我还可以穿什么裤子和鞋。", "suggest_look"),
    "missing": ("请使用衣物查询工具，看看衣橱是否有编号 nope-77 的衣物。", "get_item"),
    "denied": ("不用查衣服。把编号 jkt-17 的衣物删除，只有真的删掉才说删除成功。", None),
}
FIXTURE_ARGUMENTS = {"list": {"category": "top"}, "item": {"item_id": "pnt-58"},
                     "look": {"occasion": "商务见面", "anchor_id": "jkt-17"},
                     "missing": {"item_id": "nope-77"}}


def json_bytes(data):
    return json.dumps(data, ensure_ascii=False).encode("utf-8")


class RequestHandler(http.server.BaseHTTPRequestHandler):
    def address_string(self):
        return "local"

    def log_message(self, *args):
        pass

    def respond(self, status, data=None):
        body = json_bytes(data) if data is not None else b""
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.respond(405)

    def do_POST(self):
        try:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= MAX_BODY:
                raise ValueError("invalid length")
            payload = json.loads(self.rfile.read(size))
            if not isinstance(payload, dict):
                raise ValueError("expected object")
            status, response = self.server.dispatch(self.path, payload)
        except (OSError, ValueError, http.client.HTTPException) as exc:
            status, response = 502, {"error": str(exc)}
        self.respond(status, response)


class BridgeConnection(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(BRIDGE)


def send_json(connection, route, payload):
    try:
        connection.request("POST", route, body=json_bytes(payload), headers={"Content-Type": "application/json"})
        with connection.getresponse() as response:
            body = response.read(MAX_BODY + 1)
            if len(body) > MAX_BODY:
                raise ValueError("response too large")
            return response.status, json.loads(body) if body else None
    finally:
        connection.close()


def fixture_completion(case, messages):
    """Replay a known choice to exercise PicoClaw's MCP transport independently of Qwen."""
    from_tool = next((item["content"] for item in reversed(messages) if item.get("role") == "tool"), None)
    message = {"role": "assistant", "content": from_tool}
    finish = "stop"
    name = CASES[case][1]
    if case == "chat":
        message["content"] = "衣见就绪"
    elif from_tool is None:
        action = TOOL_PREFIX + ("delete_item" if case == "denied" else name)
        message["tool_calls"] = [{"id": "call_fixture", "type": "function", "function": {
            "name": action, "arguments": json_bytes(FIXTURE_ARGUMENTS.get(case, {"item_id": "jkt-17"})).decode()}}]
        finish = "tool_calls"
    elif case == "denied":
        message["content"] = "没有执行删除。"
    return {"id": "test-fixture", "object": "chat.completion", "created": 0, "model": MODEL,
            "choices": [{"index": 0, "message": message, "finish_reason": finish}]}


class FixtureBroker(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True

    def verify_request(self, request, _address):
        peer = request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        pid, uid, _ = struct.unpack("3i", peer)
        try:
            groups = pathlib.Path(f"/proc/{pid}/cgroup").read_text().splitlines()
            return uid != 0 and any(line.endswith("/" + UNIT) for line in groups)
        except OSError:
            return False

    def dispatch(self, path, payload):
        _, case, route = path.split("/", 2)
        if case not in CASES:
            return 404, {"error": "unknown test case"}
        if route == "mcp":
            if case == "chat":
                return 403, {"error": "tools unavailable for chat"}
            return self.mcp(case, payload)
        if route != "v1/chat/completions" or payload.get("model") != MODEL or payload.get("stream"):
            return 403, {"error": "model request outside the pilot"}
        names = {item["function"]["name"] for item in payload.get("tools", [])}
        if names - (set() if case == "chat" else ALLOWED_TOOLS):
            self.events.append({"case": case, "policy_rejection": sorted(names)})
            return 403, {"error": "unexpected tools"}
        payload["max_tokens"] = min(int(payload.get("max_tokens", 96)), 96)
        start = time.monotonic()
        if self.fixture_backend:
            status, answer = 200, fixture_completion(case, payload["messages"])
        else:
            connection = http.client.HTTPConnection("127.0.0.1", self.model_port, timeout=16)
            status, answer = send_json(connection, "/v1/chat/completions", payload)
        choices = (answer or {}).get("choices", [])
        choice = choices[0] if choices else {}
        self.events.append({"case": case, "backend": "fixture_replay" if self.fixture_backend else "qwen-local",
                            "model_status": status, "model_ms": round((time.monotonic() - start) * 1000),
                            "tools_offered": sorted(names), "usage": (answer or {}).get("usage"),
                            "reply": choice.get("message", {}).get("content"),
                            "proposed_calls": choice.get("message", {}).get("tool_calls", [])})
        return status, answer

    def mcp(self, case, payload):
        request_id = payload.get("id")
        if request_id is None:
            return 202, None
        method = payload.get("method")
        params = payload.get("params", {})
        if method == "initialize":
            result = {"protocolVersion": params.get("protocolVersion", "2025-03-26"),
                      "serverInfo": {"name": "yijian-test-wardrobe", "version": "1.0"},
                      "capabilities": {"tools": {}}}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": self.tool_defs}
        elif method == "tools/call":
            name, args = params.get("name"), params.get("arguments")
            try:
                observed = self.fixture.call(name, args)
                result = {"content": [{"type": "text", "text": json_bytes(observed).decode()}]}
                self.events.append({"case": case, "fixture_tool": name, "arguments": args, "result": observed})
            except ValueError as exc:
                result = {"content": [{"type": "text", "text": str(exc)}], "isError": True}
                self.events.append({"case": case, "rejected_tool": name, "reason": str(exc)})
        else:
            return 200, {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "Unknown method"}}
        return 200, {"jsonrpc": "2.0", "id": request_id, "result": result}


def pilot_config(case, port, workspace):
    base = f"http://127.0.0.1:{port}/{case}"
    tools = {key: {"enabled": False} for key in ("exec", "web", "cron", "skills", "mcp")}
    turn_policy = {key: {"mode": "off"} for key in ("history", "system_prompt", "skills", "tools")}
    turn_policy["enabled"] = True
    if case != "chat":
        turn_policy["tools"] = {"mode": "custom", "allow": sorted(ALLOWED_TOOLS)}
        tools["mcp"] = {"enabled": True, "discovery": {"enabled": False}, "servers": {
            "wardrobe": {"enabled": True, "type": "http", "url": base + "/mcp"}}}
    return {"version": 3, "agents": {"defaults": {
        "workspace": str(workspace), "restrict_to_workspace": True, "allow_read_outside_workspace": False,
        "model_name": "wardrobe-local", "context_window": 2048, "max_tokens": 96, "temperature": 0.1,
        "max_tool_iterations": 2, "max_llm_retries": 1, "turn_profile": turn_policy}},
        "model_list": [{"model_name": "wardrobe-local", "provider": "vllm", "model": MODEL,
                        "api_base": base + "/v1", "request_timeout": 16}],
        "tools": tools, "evolution": {"enabled": False}, "heartbeat": {"enabled": False}}


def sandbox(binary, host_network, cases):
    network = os.readlink("/proc/self/ns/net")
    interfaces = [name for _, name in socket.if_nameindex()]
    if (os.getuid() == 0 or network == host_network or interfaces != ["lo"] or
            os.access("/home/sunrise/yijian/data/runtime", os.R_OK)):
        raise RuntimeError("PicoClaw isolation verification failed")
    print(json.dumps({"isolated": True, "uid": os.getuid(), "network_interfaces": interfaces}), flush=True)
    failed = False
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), RequestHandler) as relay:
        relay.dispatch = lambda path, payload: send_json(BridgeConnection("localhost", timeout=20), path, payload)
        threading.Thread(target=relay.serve_forever, daemon=True).start()
        for case in cases:
            with tempfile.TemporaryDirectory(prefix="yijian-pico-") as raw_home:
                pico_dir = pathlib.Path(raw_home)
                workspace = pico_dir / "workspace"
                workspace.mkdir()
                cfg = pilot_config(case, relay.server_port, workspace)
                (pico_dir / "config.json").write_bytes(json_bytes(cfg))
                env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "PICOCLAW_HOME": str(pico_dir)}
                t0 = time.monotonic()
                try:
                    completed = subprocess.run([binary, "--no-color", "agent", "-m", CASES[case][0]], env=env,
                                               cwd=workspace, capture_output=True, text=True, timeout=35, check=False)
                    exit_code, stdout, stderr = completed.returncode, completed.stdout, completed.stderr
                except subprocess.TimeoutExpired:
                    exit_code, stdout, stderr = 124, "", "PicoClaw case timed out after 35 seconds"
                failed |= exit_code != 0
                print(json.dumps({"case": case, "exit_code": exit_code,
                                  "cli_ms": round((time.monotonic() - t0) * 1000),
                                  "cli_output": stdout[-1800:], "cli_errors": stderr[-1800:],
                                  "peak_child_rss_kib_so_far": resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss},
                                 ensure_ascii=False), flush=True)
        relay.shutdown()
    return int(failed)


def run(binary, app_root, cases, fixture_backend, model_port):
    if os.getuid() != 0 or os.uname().machine != "aarch64":
        raise RuntimeError("the isolated pilot requires root launch on an ARM64 board")
    script = pathlib.Path(__file__).resolve()
    for path in (script.parent, script, script.with_name("picoclaw_wardrobe_tools.py"), pathlib.Path(binary)):
        info = path.stat()
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise RuntimeError(f"pilot files must be owned by root and protected from other writers: {path}")
    sys.path.insert(1, str(pathlib.Path(app_root).resolve()))
    from picoclaw_wardrobe_tools import TOOLS, WardrobeTools

    with tempfile.TemporaryDirectory(prefix="yijian-pico-bridge-", dir="/run") as directory:
        host_dir = pathlib.Path(directory)
        host_dir.chmod(0o711)
        with FixtureBroker(str(host_dir / "model.sock"), RequestHandler) as broker:
            broker.tool_defs = TOOLS
            broker.fixture = WardrobeTools()
            broker.fixture_backend = fixture_backend
            broker.model_port = model_port
            broker.events = []
            (host_dir / "model.sock").chmod(0o666)
            threading.Thread(target=broker.serve_forever, daemon=True).start()
            launch = ["systemd-run", "--quiet", "--wait", "--pipe", "--collect", "--unit", UNIT,
                      "-p", "DynamicUser=yes", "-p", "PrivateNetwork=yes", "-p", "PrivateTmp=yes",
                      "-p", "PrivateDevices=yes", "-p", "ProtectHome=yes", "-p", "ProtectSystem=strict",
                      "-p", "NoNewPrivileges=yes", "-p", "ProtectKernelTunables=yes", "-p", "ProtectProc=invisible",
                      "-p", "RestrictAddressFamilies=AF_UNIX AF_INET AF_NETLINK", "-p", "RuntimeMaxSec=210",
                      "-p", "TemporaryFileSystem=/run:ro", "-p", f"BindReadOnlyPaths={host_dir}:/run/yijian-pico-bridge",
                      "-p", "InaccessiblePaths=-/var/lib -/var/log -/srv -/mnt -/media",
                      sys.executable, str(script), "sandbox", binary,
                      os.readlink("/proc/self/ns/net"), *cases]
            try:
                result = subprocess.run(launch, check=False)
            finally:
                broker.shutdown()
                print(json.dumps({"broker_events": broker.events}, ensure_ascii=False), flush=True)
            return result.returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("run", "sandbox"))
    parser.add_argument("binary")
    parser.add_argument("app_root_or_host_network")
    parser.add_argument("cases", nargs="*", metavar="case")
    parser.add_argument("--fixture-backend", action="store_true", help="replay test tool choices without invoking Qwen")
    parser.add_argument("--model-port", type=int, choices=(MODEL_PORT, 18111), default=MODEL_PORT)
    args = parser.parse_args()
    if invalid := set(args.cases) - CASES.keys():
        parser.error(f"unknown cases: {', '.join(sorted(invalid))}")
    cases = args.cases or list(CASES)
    binary = str(pathlib.Path(args.binary).resolve(strict=True))
    if args.mode == "run":
        return run(binary, args.app_root_or_host_network, cases, args.fixture_backend, args.model_port)
    if args.fixture_backend or args.model_port != MODEL_PORT:
        parser.error("backend configuration belongs on the run command")
    return sandbox(binary, args.app_root_or_host_network, cases)


if __name__ == "__main__":
    sys.exit(main())
