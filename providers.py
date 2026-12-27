"""API providers"""

import json, os, threading, time, urllib.error, urllib.request

from config import PROVIDER_ENV_KEYS, legacy_provider_entry


def _env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def _env_float(name, default):
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


MAX_RETRIES = _env_int("NANOCODE_RETRIES", 3)
RETRY_DELAY = _env_float("NANOCODE_RETRY_DELAY", 0.5)


class CancelledError(Exception):
    pass


def _is_retryable(err):
    if isinstance(err, urllib.error.HTTPError):
        return err.code == 429 or 500 <= err.code < 600
    if isinstance(err, CancelledError):
        return False
    return isinstance(
        err,
        (urllib.error.URLError, TimeoutError, ConnectionError, OSError),
    )


class Provider:
    kind = ""
    name = ""
    default_model = ""

    def __init__(self, api_key, reasoning=None):
        self.id = self.kind
        self.name = self.name
        self.entry = {}
        self.api_key = api_key
        self.model = os.environ.get("MODEL", self.default_model)
        self.reasoning = reasoning
        self.session_id = None
        self._cancel_event = threading.Event()
        self._active_response = None

    def cancel(self):
        self._cancel_event.set()
        response = self._active_response
        if response is not None:
            try:
                response.close()
            except Exception:
                pass

    def _post_json(self, url, payload, headers):
        attempt = 0
        while True:
            try:
                request = urllib.request.Request(
                    url, data=json.dumps(payload).encode(), headers=headers
                )
                response = urllib.request.urlopen(request, timeout=120)
                try:
                    return json.loads(response.read())
                finally:
                    response.close()
            except Exception as err:
                if attempt >= MAX_RETRIES or not _is_retryable(err):
                    raise
                attempt += 1
                time.sleep(RETRY_DELAY * (2 ** (attempt - 1)))

    def _get_json(self, url, headers):
        attempt = 0
        while True:
            try:
                request = urllib.request.Request(url, headers=headers)
                response = urllib.request.urlopen(request, timeout=30)
                try:
                    return json.loads(response.read())
                finally:
                    response.close()
            except Exception as err:
                if attempt >= MAX_RETRIES or not _is_retryable(err):
                    raise
                attempt += 1
                time.sleep(RETRY_DELAY * (2 ** (attempt - 1)))

    def _stream_sse(self, url, payload, headers, on_text, make_parser):
        attempt = 0
        cancel = threading.Event()
        self._cancel_event = cancel
        while True:
            if cancel.is_set():
                raise CancelledError()
            self._active_response = None
            response = None
            emitted = False
            parser = make_parser()

            def emit_text(chunk):
                nonlocal emitted
                if chunk:
                    emitted = True
                    if on_text:
                        on_text(chunk)

            try:
                request = urllib.request.Request(
                    url, data=json.dumps(payload).encode(), headers=headers
                )
                response = urllib.request.urlopen(request, timeout=120)
                self._active_response = response
                for raw in response:
                    if cancel.is_set():
                        raise CancelledError()
                    line = raw.decode("utf-8", errors="replace").strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if not data or data == "[DONE]":
                        continue
                    try:
                        event = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    parser.feed(event, emit_text)
                if cancel.is_set():
                    raise CancelledError()
                return parser.result()
            except CancelledError:
                raise
            except Exception as err:
                if cancel.is_set():
                    raise CancelledError() from err
                if emitted or attempt >= MAX_RETRIES or not _is_retryable(err):
                    raise
                attempt += 1
                time.sleep(RETRY_DELAY * (2 ** (attempt - 1)))
            finally:
                if response is not None:
                    try:
                        response.close()
                    except Exception:
                        pass
                if self._active_response is response:
                    self._active_response = None

    def call(self, messages, system_prompt, tools=None):
        raise NotImplementedError

    def stream(self, messages, system_prompt, tools=None, on_text=None):
        raise NotImplementedError

    def list_models(self):
        raise NotImplementedError


class _AnthropicStreamParser:
    def __init__(self):
        self.blocks = {}
        self.partial_json = {}
        self.usage = {"input_tokens": 0, "output_tokens": 0}

    def feed(self, event, emit_text):
        kind = event.get("type")
        if kind == "error":
            error = event.get("error") or {}
            raise RuntimeError(error.get("message") or "stream error")
        if kind == "message_start":
            message = event.get("message") or {}
            usage = message.get("usage") or {}
            self.usage["input_tokens"] = usage.get("input_tokens", 0) or 0
            self.usage["output_tokens"] = usage.get("output_tokens", 0) or 0
        elif kind == "content_block_start":
            index = event.get("index", len(self.blocks))
            block = dict(event.get("content_block") or {})
            if block.get("type") == "tool_use":
                block.setdefault("input", {})
                self.partial_json[index] = ""
            if block.get("type") == "text" and block.get("text"):
                emit_text(block["text"])
            self.blocks[index] = block
        elif kind == "content_block_delta":
            index = event.get("index")
            block = self.blocks.setdefault(index, {})
            delta = event.get("delta") or {}
            delta_type = delta.get("type")
            if delta_type == "text_delta":
                text = delta.get("text", "")
                block["text"] = block.get("text", "") + text
                emit_text(text)
            elif delta_type == "input_json_delta":
                self.partial_json[index] = self.partial_json.get(
                    index, ""
                ) + delta.get("partial_json", "")
            elif delta_type == "thinking_delta":
                block["thinking"] = block.get("thinking", "") + delta.get(
                    "thinking", ""
                )
            elif delta_type == "signature_delta":
                block["signature"] = block.get("signature", "") + delta.get(
                    "signature", ""
                )
            self.blocks[index] = block
        elif kind == "content_block_stop":
            index = event.get("index")
            block = self.blocks.get(index)
            if block and block.get("type") == "tool_use":
                raw = self.partial_json.pop(index, "")
                if raw:
                    try:
                        block["input"] = json.loads(raw)
                    except json.JSONDecodeError:
                        block["input"] = {}
        elif kind == "message_delta":
            usage = event.get("usage") or {}
            if "input_tokens" in usage:
                self.usage["input_tokens"] = usage.get("input_tokens", 0) or 0
            if "output_tokens" in usage:
                self.usage["output_tokens"] = usage.get("output_tokens", 0) or 0

    def result(self):
        for index, raw in self.partial_json.items():
            block = self.blocks.get(index)
            if block and block.get("type") == "tool_use" and raw:
                try:
                    block["input"] = json.loads(raw)
                except json.JSONDecodeError:
                    pass
        return {
            "content": [self.blocks[i] for i in sorted(self.blocks)],
            "usage": dict(self.usage),
        }


class _OpenAIStreamParser:
    def __init__(self):
        self.text = ""
        self.calls = {}
        self.usage = {"input_tokens": 0, "output_tokens": 0}

    def feed(self, event, emit_text):
        if event.get("error"):
            error = event["error"]
            message = error.get("message") if isinstance(error, dict) else str(error)
            raise RuntimeError(message or "stream error")
        usage = event.get("usage")
        if usage:
            self.usage["input_tokens"] = usage.get("prompt_tokens", 0) or 0
            self.usage["output_tokens"] = (
                usage.get("completion_tokens", 0) or 0
            )
        choices = event.get("choices") or []
        if not choices:
            return
        delta = choices[0].get("delta") or {}
        content = delta.get("content")
        if isinstance(content, list):
            content = "".join(
                part.get("text", "")
                for part in content
                if isinstance(part, dict)
            )
        if content:
            self.text += content
            emit_text(content)
        for tool_call in delta.get("tool_calls") or []:
            index = tool_call.get("index", len(self.calls))
            call = self.calls.setdefault(
                index, {"id": None, "name": "", "arguments": ""}
            )
            if tool_call.get("id"):
                call["id"] = tool_call["id"]
            function = tool_call.get("function") or {}
            if function.get("name"):
                call["name"] += function["name"]
            if function.get("arguments"):
                call["arguments"] += function["arguments"]

    def result(self):
        content = []
        if self.text:
            content.append({"type": "text", "text": self.text})
        for index in sorted(self.calls):
            call = self.calls[index]
            arguments = call["arguments"]
            try:
                arguments = json.loads(arguments or "{}")
            except json.JSONDecodeError:
                arguments = {}
            content.append(
                {
                    "type": "tool_use",
                    "id": call["id"] or f"call_{index}",
                    "name": call["name"],
                    "input": arguments,
                }
            )
        return {"content": content, "usage": dict(self.usage)}


class AnthropicProvider(Provider):
    """Anthropic Messages API (also used by Anthropic-compatible APIs)"""

    kind = "anthropic"
    name = "Anthropic"
    default_model = "claude-opus-4-5"
    default_base_url = "https://api.anthropic.com"
    thinking_budgets = {"low": 1024, "medium": 2048, "high": 4096}

    def __init__(
        self, api_key, base_url=None, reasoning=None, auth="x-api-key",
        headers=None, models_url=None
    ):
        super().__init__(api_key, reasoning)
        self.base_url = (
            base_url
            or os.environ.get("ANTHROPIC_BASE_URL")
            or self.default_base_url
        ).rstrip("/")
        self.auth_style = auth
        self.extra_headers_map = dict(headers or {})
        self.models_url = models_url

    def auth_headers(self):
        if self.auth_style == "bearer":
            return {"Authorization": f"Bearer {self.api_key}"}
        return {"x-api-key": self.api_key}

    def _headers(self):
        return {
            **self.extra_headers_map,
            "Content-Type": "application/json",
            "anthropic-version": "2023-06-01",
            **self.auth_headers(),
        }

    def _payload(self, messages, system_prompt, tools=None):
        payload = {
            "model": self.model,
            "max_tokens": 8192,
            "system": system_prompt,
            "messages": messages,
        }
        if tools:
            payload["tools"] = [tool.schema() for tool in tools]
        budget = self.thinking_budgets.get(self.reasoning)
        if budget:
            payload["thinking"] = {"type": "enabled", "budget_tokens": budget}
        return payload

    def call(self, messages, system_prompt, tools=None):
        data = self._post_json(
            f"{self.base_url}/v1/messages",
            self._payload(messages, system_prompt, tools),
            self._headers(),
        )
        usage = data.get("usage") or {}
        return {
            "content": data.get("content", []),
            "usage": {
                "input_tokens": usage.get("input_tokens", 0),
                "output_tokens": usage.get("output_tokens", 0),
            },
        }

    def stream(self, messages, system_prompt, tools=None, on_text=None):
        payload = self._payload(messages, system_prompt, tools)
        payload["stream"] = True
        return self._stream_sse(
            f"{self.base_url}/v1/messages",
            payload,
            self._headers(),
            on_text,
            _AnthropicStreamParser,
        )

    def list_models(self):
        data = self._get_json(
            self.models_url or f"{self.base_url}/v1/models",
            {
                **self.extra_headers_map,
                "anthropic-version": "2023-06-01",
                **self.auth_headers(),
            },
        )
        return [item["id"] for item in data.get("data", []) if item.get("id")]


class OpenRouterProvider(AnthropicProvider):
    kind = "openrouter"
    name = "OpenRouter"
    default_model = "anthropic/claude-opus-4.5"
    default_base_url = "https://openrouter.ai/api"

    def __init__(
        self, api_key, base_url=None, reasoning=None, headers=None,
        models_url=None
    ):
        super().__init__(
            api_key,
            base_url or self.default_base_url,
            reasoning,
            auth="bearer",
            headers=headers,
            models_url=models_url,
        )

    def auth_headers(self):
        return {"Authorization": f"Bearer {self.api_key}"}


class OpenAIProvider(Provider):
    """OpenAI Chat Completions API (OpenAI-compatible APIs)"""

    kind = "openai"
    name = "OpenAI"
    default_model = "gpt-5.2"
    default_base_url = "https://api.openai.com/v1"

    def __init__(
        self, api_key, base_url=None, reasoning=None, headers=None,
        models_url=None
    ):
        super().__init__(api_key, reasoning)
        self.base_url = (
            base_url or os.environ.get("OPENAI_BASE_URL") or self.default_base_url
        ).rstrip("/")
        self.extra_headers_map = dict(headers or {})
        self.models_url = models_url

    def auth_headers(self):
        if not self.api_key:
            return {}
        return {"Authorization": f"Bearer {self.api_key}"}

    def extra_headers(self):
        return dict(self.extra_headers_map)

    def _headers(self):
        return {
            **self.extra_headers(),
            "Content-Type": "application/json",
            **self.auth_headers(),
        }

    def _payload(self, messages, system_prompt, tools=None):
        payload = {
            "model": self.model,
            "max_tokens": 8192,
            "messages": self.build_messages(messages, system_prompt),
        }
        if tools:
            payload["tools"] = [self.build_tool(tool) for tool in tools]
        if self.reasoning in ("low", "medium", "high"):
            payload["reasoning_effort"] = self.reasoning
        return payload

    def call(self, messages, system_prompt, tools=None):
        data = self._post_json(
            f"{self.base_url}/chat/completions",
            self._payload(messages, system_prompt, tools),
            self._headers(),
        )
        usage = data.get("usage") or {}
        return {
            "content": self.parse_response(data),
            "usage": {
                "input_tokens": usage.get("prompt_tokens", 0),
                "output_tokens": usage.get("completion_tokens", 0),
            },
        }

    def stream(self, messages, system_prompt, tools=None, on_text=None):
        payload = self._payload(messages, system_prompt, tools)
        payload["stream"] = True
        payload["stream_options"] = {"include_usage": True}
        return self._stream_sse(
            f"{self.base_url}/chat/completions",
            payload,
            self._headers(),
            on_text,
            _OpenAIStreamParser,
        )

    def list_models(self):
        data = self._get_json(
            self.models_url or f"{self.base_url}/models",
            {**self.extra_headers(), **self.auth_headers()},
        )
        return [item["id"] for item in data.get("data", []) if item.get("id")]

    @staticmethod
    def build_messages(messages, system_prompt):
        result = [{"role": "system", "content": system_prompt}]
        for msg in messages:
            content = msg["content"]
            if isinstance(content, str):
                result.append({"role": msg["role"], "content": content})
                continue
            if msg["role"] == "assistant":
                text = "\n".join(
                    block["text"] for block in content if block["type"] == "text"
                )
                calls = [
                    {
                        "id": block["id"],
                        "type": "function",
                        "function": {
                            "name": block["name"],
                            "arguments": json.dumps(block["input"]),
                        },
                    }
                    for block in content
                    if block["type"] == "tool_use"
                ]
                converted = {"role": "assistant", "content": text or None}
                if calls:
                    converted["tool_calls"] = calls
                result.append(converted)
            else:
                for block in content:
                    if block["type"] == "tool_result":
                        result.append(
                            {
                                "role": "tool",
                                "tool_call_id": block["tool_use_id"],
                                "content": block["content"],
                            }
                        )
                    elif block["type"] == "text":
                        result.append({"role": "user", "content": block["text"]})
        return result

    @staticmethod
    def build_tool(tool):
        schema = tool.schema()
        return {
            "type": "function",
            "function": {
                "name": schema["name"],
                "description": schema["description"],
                "parameters": schema["input_schema"],
            },
        }

    @staticmethod
    def parse_response(data):
        message = data["choices"][0]["message"]
        content = []
        text = message.get("content")
        if isinstance(text, list):
            text = "".join(
                part.get("text", "") for part in text if isinstance(part, dict)
            )
        if text:
            content.append({"type": "text", "text": text})
        for idx, call in enumerate(message.get("tool_calls") or []):
            function = call["function"]
            args = function.get("arguments", "{}")
            if isinstance(args, str):
                try:
                    args = json.loads(args or "{}")
                except json.JSONDecodeError:
                    args = {}
            content.append(
                {
                    "type": "tool_use",
                    "id": call.get("id") or f"call_{idx}",
                    "name": function["name"],
                    "input": args,
                }
            )
        return content


class OpenCodeGoProvider(OpenAIProvider):
    """OpenCode Go subscription (OpenAI-compatible inference API)"""

    kind = "opencode-go"
    name = "OpenCode Go"
    default_model = "deepseek-v4.1-flash"
    default_base_url = "https://opencode.ai/inference/go/openai/v1"
    default_models_url = "https://opencode.ai/inference/go/v1/models"

    def __init__(
        self, api_key, base_url=None, reasoning=None, headers=None,
        models_url=None
    ):
        super().__init__(
            api_key,
            base_url,
            reasoning,
            headers=headers,
            models_url=models_url,
        )
        if base_url is None:
            self.base_url = (
                os.environ.get("OPENCODE_GO_BASE_URL") or self.default_base_url
            ).rstrip("/")
        self.models_url = (
            models_url
            or os.environ.get("OPENCODE_GO_MODELS_URL")
            or self.default_models_url
        )

    def extra_headers(self):
        headers = super().extra_headers()
        headers["User-Agent"] = "nanocode/1.0"
        if self.session_id:
            headers["x-opencode-session"] = self.session_id
        return headers

    def list_models(self):
        data = self._get_json(
            self.models_url,
            {**self.extra_headers(), **self.auth_headers()},
        )
        return [
            item["id"]
            for item in data.get("data", [])
            if item.get("id") and item.get("type", "chat") == "chat"
        ]


def _has_credentials(kind):
    if kind == "openrouter":
        return bool(os.environ.get("OPENROUTER_API_KEY"))
    if kind == "anthropic":
        return bool(
            os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_BASE_URL")
        )
    if kind == "openai":
        return bool(
            os.environ.get("OPENAI_API_KEY") or os.environ.get("OPENAI_BASE_URL")
        )
    if kind == "opencode-go":
        return bool(os.environ.get("OPENCODE_API_KEY"))
    return False


def resolve_provider_kind(preferred=None, configured_key=None):
    env_kind = os.environ.get("PROVIDER", "").lower()
    if env_kind:
        return env_kind
    if preferred and (configured_key or _has_credentials(preferred)):
        return preferred
    if os.environ.get("OPENROUTER_API_KEY"):
        return "openrouter"
    if _has_credentials("anthropic"):
        return "anthropic"
    if _has_credentials("openai"):
        return "openai"
    if _has_credentials("opencode-go"):
        return "opencode-go"
    return preferred or "anthropic"


def make_provider(entry, model=None, reasoning=None, api_key=None):
    if isinstance(entry, str):
        legacy = legacy_provider_entry(entry, api_key=api_key)
        if legacy is None:
            raise ValueError(f"unknown provider: {entry}")
        entry = legacy
    provider_type = entry.get("type")
    if provider_type is None:
        legacy = legacy_provider_entry(entry.get("id", ""))
        if legacy is None:
            raise ValueError(f"unknown provider: {entry}")
        provider_type = legacy["type"]
    if api_key is None:
        api_key = entry.get("api_key")
        if not api_key:
            env_name = PROVIDER_ENV_KEYS.get(provider_type)
            api_key = os.environ.get(env_name, "") if env_name else ""
    effective_reasoning = (
        reasoning if reasoning is not None else entry.get("reasoning")
    )
    if isinstance(effective_reasoning, str):
        effective_reasoning = effective_reasoning.lower() or None
    if provider_type == "openai-chat":
        provider = OpenAIProvider(
            api_key,
            base_url=entry.get("base_url"),
            reasoning=effective_reasoning,
            headers=entry.get("headers"),
            models_url=entry.get("models_url"),
        )
    elif provider_type == "anthropic-messages":
        provider = AnthropicProvider(
            api_key,
            base_url=entry.get("base_url"),
            reasoning=effective_reasoning,
            auth=entry.get("auth") or "x-api-key",
            headers=entry.get("headers"),
            models_url=entry.get("models_url"),
        )
    elif provider_type == "openrouter":
        provider = OpenRouterProvider(
            api_key,
            base_url=entry.get("base_url"),
            reasoning=effective_reasoning,
            headers=entry.get("headers"),
            models_url=entry.get("models_url"),
        )
    elif provider_type == "opencode-go":
        provider = OpenCodeGoProvider(
            api_key,
            base_url=entry.get("base_url"),
            reasoning=effective_reasoning,
            headers=entry.get("headers"),
            models_url=entry.get("models_url"),
        )
    else:
        raise ValueError(f"unknown provider type: {provider_type}")
    provider.id = str(entry.get("id") or provider_type)
    provider.name = str(entry.get("name") or provider.name)
    provider.entry = entry
    if model:
        provider.model = model
    elif not os.environ.get("MODEL") and entry.get("default_model"):
        provider.model = entry["default_model"]
    return provider
