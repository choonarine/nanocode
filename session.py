"""Session persistence"""

import os
from datetime import datetime, timezone
from uuid import uuid4

from config import SESSIONS_DIR, load_json, save_json


def _now():
    return datetime.now(timezone.utc).isoformat()


def _now_session():
    return {
        "id": str(uuid4()),
        "cwd": os.getcwd(),
        "created_at": _now(),
        "updated_at": _now(),
        "provider": "",
        "model": "",
        "reasoning": None,
        "messages": [],
        "usage": {},
        "last_tokens": 0,
    }


def _normalize(session):
    session.setdefault("messages", [])
    session.setdefault("usage", {})
    session.setdefault("last_tokens", 0)
    session.setdefault("reasoning", None)
    return session


def new_session(provider, model, reasoning=None):
    session = _now_session()
    session["provider"] = provider
    session["model"] = model
    session["reasoning"] = reasoning
    session["usage"] = {
        "requests": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
    }
    return session


def record_usage(session, usage):
    stats = session.setdefault("usage", {})
    usage = usage or {}
    for key in ("input_tokens", "output_tokens"):
        stats[key] = stats.get(key, 0) + int(usage.get(key, 0) or 0)
    stats["requests"] = stats.get("requests", 0) + 1
    stats["total_tokens"] = stats.get("input_tokens", 0) + stats.get(
        "output_tokens", 0
    )
    return stats


def _save(session, directory):
    session["updated_at"] = _now()
    metadata = {
        key: value
        for key, value in session.items()
        if key not in ("messages", "usage", "last_tokens")
    }
    save_json(directory / "session.json", metadata)
    messages = session.get("messages", [])
    save_json(directory / "messages.json", messages)
    usage = dict(session.get("usage", {}))
    usage["message_count"] = len(messages)
    usage["last_tokens"] = session.get("last_tokens", 0)
    save_json(directory / "usage.json", usage)


def save_session(session):
    _save(session, SESSIONS_DIR / session["id"])


def _load(directory):
    metadata = load_json(directory / "session.json", None)
    if not isinstance(metadata, dict):
        raise FileNotFoundError(f"session not found: {directory.name}")
    messages = load_json(directory / "messages.json", metadata.pop("messages", []))
    usage = load_json(directory / "usage.json", {})
    session = _normalize(metadata)
    session["messages"] = messages if isinstance(messages, list) else []
    session["usage"] = usage if isinstance(usage, dict) else {}
    session["last_tokens"] = session["usage"].pop("last_tokens", 0)
    session["usage"].pop("message_count", None)
    return session


def load_session(session_id):
    directory = SESSIONS_DIR / session_id
    if not (directory / "session.json").exists():
        matches = [
            path
            for path in SESSIONS_DIR.glob(f"{session_id}*")
            if path.is_dir() and (path / "session.json").exists()
        ]
        if len(matches) == 1:
            directory = matches[0]
        elif len(matches) > 1:
            raise ValueError(f"ambiguous session id: {session_id}")
    return _load(directory)


def latest_session(cwd):
    candidates = []
    for path in SESSIONS_DIR.glob("*/session.json"):
        metadata = load_json(path, None)
        if isinstance(metadata, dict) and metadata.get("cwd") == cwd:
            candidates.append(metadata)
    latest = max(candidates, key=lambda s: s.get("updated_at", ""), default=None)
    return _load(SESSIONS_DIR / latest["id"]) if latest else None
