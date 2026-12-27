"""Config files"""

import json, os
from pathlib import Path

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "nanocode"
PROVIDER_FILE = CONFIG_DIR / "provider.json"
MODELS_CACHE_FILE = CONFIG_DIR / "models-cache.json"
PERMISSIONS_FILE = CONFIG_DIR / "permissions.json"
HOOKS_FILE = CONFIG_DIR / "hooks.json"
HOOKS_TRUST_FILE = CONFIG_DIR / "trusted-hooks.json"
MCP_FILE = CONFIG_DIR / "mcp.json"
SKILLS_DIR = CONFIG_DIR / "skills"
SESSIONS_DIR = CONFIG_DIR / "sessions"
DEFAULT_PERMISSION_MODE = "ask"
PERMISSION_MODES = ("ask", "allow")

PROVIDER_TYPES = {
    "anthropic": "anthropic-messages",
    "anthropic-messages": "anthropic-messages",
    "openai": "openai-chat",
    "openai-chat": "openai-chat",
    "openai-completion": "openai-chat",
    "openai-completions": "openai-chat",
    "openrouter": "openrouter",
    "opencode-go": "opencode-go",
    "opencode_go": "opencode-go",
}
PROVIDER_DEFAULT_NAMES = {
    "anthropic-messages": "Anthropic",
    "openai-chat": "OpenAI",
    "openrouter": "OpenRouter",
    "opencode-go": "OpenCode Go",
}
PROVIDER_ENV_KEYS = {
    "anthropic-messages": "ANTHROPIC_API_KEY",
    "openai-chat": "OPENAI_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "opencode-go": "OPENCODE_API_KEY",
}
LEGACY_PROVIDER_IDS = {
    "anthropic": "anthropic",
    "anthropic-messages": "anthropic",
    "openai": "openai",
    "openai-chat": "openai",
    "openai-completion": "openai",
    "openai-completions": "openai",
    "openrouter": "openrouter",
    "opencode-go": "opencode-go",
    "opencode_go": "opencode-go",
}


def load_json(path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return default


def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def normalize_provider_entry(item):
    if not isinstance(item, dict):
        return None
    raw_id = str(item.get("id") or "").strip()
    raw_type = str(item.get("type") or "").strip()
    if not raw_type:
        raw_type = raw_id
    provider_type = PROVIDER_TYPES.get(raw_type.lower())
    if not provider_type:
        return None
    entry_id = raw_id or provider_type
    entry = {
        "id": entry_id,
        "name": str(
            item.get("name")
            or PROVIDER_DEFAULT_NAMES.get(provider_type)
            or entry_id
        ),
        "type": provider_type,
    }
    for key in (
        "base_url",
        "models_url",
        "api_key",
        "auth",
        "default_model",
        "reasoning",
    ):
        if key not in item:
            continue
        value = item.get(key)
        if value is None:
            continue
        if key == "api_key":
            entry[key] = str(value)
        elif str(value).strip():
            entry[key] = str(value)
    if isinstance(item.get("headers"), dict):
        entry["headers"] = {
            str(key): str(value)
            for key, value in item["headers"].items()
        }
    if "enabled" in item:
        entry["enabled"] = bool(item["enabled"])
    return entry


def legacy_provider_entry(kind, api_key=None, reasoning=None):
    kind_norm = str(kind or "").strip().lower()
    provider_type = PROVIDER_TYPES.get(kind_norm)
    if not provider_type:
        return None
    entry_id = LEGACY_PROVIDER_IDS.get(kind_norm, provider_type)
    item = {
        "id": entry_id,
        "name": PROVIDER_DEFAULT_NAMES.get(provider_type),
        "type": provider_type,
    }
    if api_key is not None:
        item["api_key"] = api_key
    if reasoning:
        item["reasoning"] = reasoning
    return normalize_provider_entry(item)


def load_provider_config():
    data = load_json(PROVIDER_FILE, {})
    if not isinstance(data, dict):
        data = {}
    providers_raw = data.get("providers")
    if isinstance(providers_raw, list):
        entries = []
        seen = set()
        for item in providers_raw:
            entry = normalize_provider_entry(item)
            if entry and entry["id"] not in seen:
                entries.append(entry)
                seen.add(entry["id"])
        active = data.get("active")
        if active not in seen:
            active = entries[0]["id"] if entries else None
        return {"active": active, "providers": entries}
    kind = data.get("provider")
    if isinstance(kind, str) and kind.strip():
        entry = legacy_provider_entry(
            kind, data.get("api_key"), data.get("reasoning")
        )
        if entry:
            migrated = {"active": entry["id"], "providers": [entry]}
            save_provider_config(migrated)
            return migrated
    return {"active": None, "providers": []}


def save_provider_config(config):
    entries = []
    seen = set()
    for item in config.get("providers", []):
        entry = normalize_provider_entry(item)
        if entry and entry["id"] not in seen:
            entries.append(entry)
            seen.add(entry["id"])
    active = config.get("active")
    if active not in seen:
        active = entries[0]["id"] if entries else None
    save_json(PROVIDER_FILE, {"active": active, "providers": entries})


def load_models_cache():
    data = load_json(MODELS_CACHE_FILE, {})
    if not isinstance(data, dict):
        data = {}
    if not isinstance(data.get("selected"), dict):
        data["selected"] = {}
    if not isinstance(data.get("models"), dict):
        data["models"] = {}
    return data


def save_models_cache(cache):
    save_json(MODELS_CACHE_FILE, cache)


def load_permissions():
    data = load_json(PERMISSIONS_FILE, {})
    mode = data.get("mode") if isinstance(data, dict) else None
    if mode in PERMISSION_MODES:
        return mode
    return DEFAULT_PERMISSION_MODE


def save_permissions(mode):
    if mode not in PERMISSION_MODES:
        mode = DEFAULT_PERMISSION_MODE
    save_json(PERMISSIONS_FILE, {"mode": mode})
