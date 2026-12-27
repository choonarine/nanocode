"""Lifecycle hooks"""

import hashlib, json, os, re, subprocess
from dataclasses import dataclass, field
from pathlib import Path

from config import HOOKS_FILE, HOOKS_TRUST_FILE, load_json, save_json

DEFAULT_TIMEOUT = 10.0


@dataclass
class HookResult:
    blocked: bool = False
    reason: str = ""
    contexts: list = field(default_factory=list)
    updated_input: dict | None = None
    system_messages: list = field(default_factory=list)


def _entry_hash(entry):
    payload = {
        "event": entry["event"],
        "matcher": entry["matcher"],
        "command": entry["command"],
        "timeout": entry["timeout"],
        "status_message": entry["status_message"],
        "source": entry["source"],
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True).encode()
    ).hexdigest()


def _load_trusted():
    data = load_json(HOOKS_TRUST_FILE, {})
    trusted = data.get("trusted") if isinstance(data, dict) else None
    return trusted if isinstance(trusted, dict) else {}


def _save_trusted(trusted):
    save_json(HOOKS_TRUST_FILE, {"trusted": trusted})


def _load_file(path, scope):
    data = load_json(path, None)
    if not isinstance(data, dict):
        return []
    hooks_obj = data.get("hooks")
    if not isinstance(hooks_obj, dict):
        return []
    entries = []
    for event, groups in hooks_obj.items():
        if not isinstance(groups, list):
            continue
        for group in groups:
            if not isinstance(group, dict):
                continue
            matcher = group.get("matcher") or ""
            handlers = group.get("hooks")
            if not isinstance(handlers, list):
                continue
            for handler in handlers:
                if not isinstance(handler, dict):
                    continue
                if handler.get("type", "command") != "command":
                    continue
                command = handler.get("command")
                if not isinstance(command, str) or not command.strip():
                    continue
                try:
                    timeout = float(handler.get("timeout", DEFAULT_TIMEOUT))
                except (TypeError, ValueError):
                    timeout = DEFAULT_TIMEOUT
                if timeout <= 0:
                    timeout = DEFAULT_TIMEOUT
                entry = {
                    "event": event,
                    "matcher": str(matcher),
                    "command": command,
                    "timeout": timeout,
                    "status_message": str(handler.get("statusMessage") or ""),
                    "source": str(path),
                    "scope": scope,
                }
                entry["hash"] = _entry_hash(entry)
                entries.append(entry)
    return entries


def list_hooks(cwd=None):
    cwd = Path(cwd or Path.cwd()).resolve()
    entries = []
    entries.extend(_load_file(HOOKS_FILE, "global"))
    entries.extend(_load_file(cwd / ".nanocode" / "hooks.json", "project"))
    trusted = _load_trusted()
    for entry in entries:
        entry["trusted"] = entry["hash"] in trusted
    return entries


def trust_hook(entry):
    trusted = _load_trusted()
    trusted[entry["hash"]] = {
        "event": entry["event"],
        "matcher": entry["matcher"],
        "command": entry["command"],
        "source": entry["source"],
    }
    _save_trusted(trusted)
    entry["trusted"] = True
    return True


def untrust_hook(entry):
    trusted = _load_trusted()
    trusted.pop(entry["hash"], None)
    _save_trusted(trusted)
    entry["trusted"] = False
    return False


def _matches(entry, matcher_value):
    matcher = entry.get("matcher") or ""
    if not matcher or matcher == "*" or matcher_value is None:
        return True
    try:
        return re.search(matcher, str(matcher_value)) is not None
    except re.error:
        return False


def _apply_output(result, data):
    message = data.get("systemMessage")
    if isinstance(message, str) and message.strip():
        result.system_messages.append(message.strip())
    if data.get("decision") == "block":
        result.blocked = True
        result.reason = str(
            data.get("reason")
            or data.get("stopReason")
            or result.reason
            or "blocked by hook"
        )
    context = data.get("additionalContext")
    if isinstance(context, str) and context.strip():
        result.contexts.append(context.strip())
    specific = data.get("hookSpecificOutput")
    if isinstance(specific, dict):
        decision = specific.get("permissionDecision")
        if decision in ("deny", "block"):
            result.blocked = True
            result.reason = str(
                specific.get("permissionDecisionReason")
                or specific.get("reason")
                or result.reason
                or "denied by hook"
            )
        if specific.get("decision") == "block":
            result.blocked = True
            result.reason = str(
                specific.get("reason") or result.reason or "blocked by hook"
            )
        specific_context = specific.get("additionalContext")
        if isinstance(specific_context, str) and specific_context.strip():
            result.contexts.append(specific_context.strip())
        if isinstance(specific.get("updatedInput"), dict):
            result.updated_input = specific["updatedInput"]


def run_event(event, payload, cwd=None, matcher_value=None):
    cwd = str(Path(cwd or payload.get("cwd") or Path.cwd()).resolve())
    result = HookResult()
    matching = [
        entry
        for entry in list_hooks(cwd)
        if entry["event"] == event
        and entry["trusted"]
        and _matches(entry, matcher_value)
    ]
    for entry in matching:
        env = os.environ.copy()
        env["NANOCODE_PROJECT_DIR"] = cwd
        if payload.get("session_id"):
            env["NANOCODE_SESSION_ID"] = str(payload["session_id"])
        try:
            proc = subprocess.run(
                entry["command"],
                shell=True,
                cwd=cwd,
                env=env,
                input=json.dumps(payload, ensure_ascii=False),
                text=True,
                capture_output=True,
                timeout=entry["timeout"],
            )
        except subprocess.TimeoutExpired:
            result.system_messages.append(
                f"Hook timed out: {entry['command']}"
            )
            continue
        except OSError as err:
            result.system_messages.append(f"Hook failed to start: {err}")
            continue
        stdout = proc.stdout.strip()
        stderr = proc.stderr.strip()
        if proc.returncode == 2:
            result.blocked = True
            result.reason = stderr or stdout or "blocked by hook"
            continue
        if proc.returncode != 0:
            result.system_messages.append(
                f"Hook exited {proc.returncode}: {(stderr or stdout)[:200]}"
            )
            continue
        data = None
        if stdout:
            try:
                parsed = json.loads(stdout)
                if isinstance(parsed, dict):
                    data = parsed
            except json.JSONDecodeError:
                data = None
        if data is None:
            if stdout and event in ("SessionStart", "UserPromptSubmit"):
                result.contexts.append(stdout)
            continue
        _apply_output(result, data)
    return result
