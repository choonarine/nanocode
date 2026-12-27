"""MCP stdio client and manager"""

import hashlib, json, os, re, subprocess, threading, time
from pathlib import Path

from config import MCP_FILE, load_json
from tool import TOOLS, Tool, register

PROTOCOL_VERSION = "2025-06-18"
DEFAULT_TIMEOUT = 30.0


def _sanitize(name):
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(name))


def make_tool_name(server_name, tool_name):
    name = f"mcp__{_sanitize(server_name)}__{_sanitize(tool_name)}"
    if len(name) > 64:
        digest = hashlib.sha1(name.encode()).hexdigest()[:8]
        name = name[:55] + "_" + digest
    return name


class MCPClient:
    def __init__(self, name, command, args, env, cwd, timeout):
        self.name = name
        self.command = command
        self.args = args
        self.env = env
        self.cwd = cwd
        self.timeout = timeout
        self.proc = None
        self._responses = {}
        self._cond = threading.Condition()
        self._write_lock = threading.Lock()
        self._closed = False
        self._next_id = 1
        self._reader = None

    def _write(self, message):
        line = json.dumps(message, ensure_ascii=False, separators=(",", ":"))
        with self._write_lock:
            if self.proc is None or self.proc.poll() is not None:
                raise RuntimeError("MCP server process is not running")
            try:
                self.proc.stdin.write(line + "\n")
                self.proc.stdin.flush()
            except OSError as err:
                raise RuntimeError(f"failed to write to MCP server: {err}")

    def _read_loop(self):
        try:
            for raw in self.proc.stdout:
                line = raw.strip()
                if not line:
                    continue
                try:
                    message = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(message, dict):
                    continue
                if "id" in message and (
                    "result" in message or "error" in message
                ):
                    with self._cond:
                        self._responses[message["id"]] = message
                        self._cond.notify_all()
                elif "method" in message and "id" in message:
                    self._handle_server_request(message)
        except Exception:
            pass
        finally:
            with self._cond:
                self._closed = True
                self._cond.notify_all()

    def _handle_server_request(self, message):
        method = message.get("method")
        request_id = message.get("id")
        if method == "ping":
            response = {"jsonrpc": "2.0", "id": request_id, "result": {}}
        elif method == "roots/list":
            response = {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"roots": []},
            }
        else:
            response = {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {
                    "code": -32601,
                    "message": f"Method not found: {method}",
                },
            }
        try:
            self._write(response)
        except Exception:
            pass

    def request(self, method, params=None, timeout=None):
        with self._cond:
            request_id = self._next_id
            self._next_id += 1
        message = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            message["params"] = params
        self._write(message)
        wait_timeout = self.timeout if timeout is None else timeout
        deadline = time.monotonic() + wait_timeout
        with self._cond:
            while request_id not in self._responses:
                if self._closed:
                    raise RuntimeError("MCP server closed connection")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        f"MCP request timed out: {method}"
                    )
                self._cond.wait(remaining)
            response = self._responses.pop(request_id)
        if "error" in response:
            error = response["error"]
            if isinstance(error, dict):
                raise RuntimeError(error.get("message") or str(error))
            raise RuntimeError(str(error))
        return response.get("result")

    def notify(self, method, params=None):
        message = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        self._write(message)

    def start(self):
        self.proc = subprocess.Popen(
            [self.command, *self.args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=self.cwd,
            env=self.env,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        self._reader = threading.Thread(
            target=self._read_loop, daemon=True
        )
        self._reader.start()
        self.request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "nanocode", "version": "1.0"},
            },
        )
        self.notify("notifications/initialized")

    def list_tools(self):
        tools = []
        cursor = None
        while True:
            params = {"cursor": cursor} if cursor else {}
            result = self.request("tools/list", params) or {}
            tools.extend(result.get("tools", []))
            cursor = result.get("nextCursor")
            if not cursor:
                break
        return tools

    def call_tool(self, name, arguments):
        result = self.request(
            "tools/call", {"name": name, "arguments": arguments}
        )
        content = result.get("content") if isinstance(result, dict) else None
        parts = []
        if isinstance(content, list):
            for item in content:
                if isinstance(item, dict):
                    kind = item.get("type")
                    if kind == "text":
                        parts.append(str(item.get("text", "")))
                    elif kind == "resource":
                        resource = item.get("resource") or {}
                        text = resource.get("text")
                        if text is not None:
                            parts.append(str(text))
                        else:
                            parts.append(
                                json.dumps(resource, ensure_ascii=False)
                            )
                    else:
                        parts.append(json.dumps(item, ensure_ascii=False))
                else:
                    parts.append(str(item))
        text = "\n".join(parts)
        if isinstance(result, dict) and result.get("isError"):
            return f"error: {text or 'MCP tool failed'}"
        return text or "(empty)"

    def close(self):
        proc = self.proc
        if proc is None:
            return
        self._closed = True
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=1)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


class MCPTool(Tool):
    def __init__(
        self, server_name, tool_name, registered_name, description,
        input_schema, client
    ):
        self.server_name = server_name
        self.tool_name = tool_name
        self.name = registered_name
        self.description = description or f"MCP tool {server_name}/{tool_name}"
        self.params = {}
        if isinstance(input_schema, dict):
            self.input_schema = dict(input_schema)
        else:
            self.input_schema = {"type": "object", "properties": {}}
        self.client = client

    def schema(self):
        schema = dict(self.input_schema)
        schema.setdefault("type", "object")
        if schema.get("type") == "object":
            schema.setdefault("properties", {})
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": schema,
        }

    def run(self, args):
        return self.client.call_tool(self.tool_name, args)


def load_servers(cwd=None):
    cwd = Path(cwd or Path.cwd()).resolve()
    servers = {}
    paths = (MCP_FILE, cwd / ".nanocode" / "mcp.json")
    for path in paths:
        data = load_json(path, None)
        if not isinstance(data, dict):
            continue
        raw = (
            data.get("servers")
            or data.get("mcpServers")
            or data.get("mcp")
        )
        if not isinstance(raw, dict):
            continue
        for name, config in raw.items():
            if isinstance(config, dict):
                servers[str(name)] = config
    return servers


class MCPManager:
    def __init__(self, cwd=None):
        self.cwd = Path(cwd or Path.cwd()).resolve()
        self.clients = {}
        self.servers = {}

    def start(self):
        for name, config in load_servers(self.cwd).items():
            if config.get("enabled", True) is False:
                continue
            command = config.get("command")
            if not isinstance(command, str) or not command.strip():
                self.servers[name] = {
                    "connected": False,
                    "tools": [],
                    "error": "missing command",
                }
                continue
            args = config.get("args") or []
            if not isinstance(args, list):
                args = [str(args)]
            args = [os.path.expandvars(str(arg)) for arg in args]
            env = os.environ.copy()
            extra_env = config.get("env")
            if isinstance(extra_env, dict):
                env.update(
                    {
                        str(key): os.path.expandvars(str(value))
                        for key, value in extra_env.items()
                    }
                )
            try:
                timeout = float(config.get("timeout", DEFAULT_TIMEOUT))
            except (TypeError, ValueError):
                timeout = DEFAULT_TIMEOUT
            if timeout <= 0:
                timeout = DEFAULT_TIMEOUT
            cwd = config.get("cwd")
            server_cwd = (
                os.path.expandvars(str(cwd)) if cwd else str(self.cwd)
            )
            client = MCPClient(
                name,
                os.path.expandvars(command),
                args,
                env,
                server_cwd,
                timeout,
            )
            try:
                client.start()
                tools = client.list_tools()
            except Exception as err:
                client.close()
                self.servers[name] = {
                    "connected": False,
                    "tools": [],
                    "error": str(err),
                }
                continue
            self.clients[name] = client
            registered = []
            for tool in tools:
                if not isinstance(tool, dict):
                    continue
                tool_name = tool.get("name")
                if not isinstance(tool_name, str) or not tool_name:
                    continue
                registered_name = make_tool_name(name, tool_name)
                if registered_name in TOOLS:
                    continue
                register(
                    MCPTool(
                        name,
                        tool_name,
                        registered_name,
                        tool.get("description") or "",
                        tool.get("inputSchema"),
                        client,
                    )
                )
                registered.append(tool_name)
            self.servers[name] = {
                "connected": True,
                "tools": registered,
                "error": None,
            }
        return self

    def close(self):
        for client in self.clients.values():
            client.close()
        self.clients.clear()
