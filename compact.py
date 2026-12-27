"""Conversation compaction"""

import json, os

from session import record_usage

DEFAULT_THRESHOLD = 100_000
SUMMARY_SYSTEM = "You summarize conversations for a coding assistant."
SUMMARY_PROMPT = (
    "Summarize this conversation so work can continue. Preserve user goals, "
    "decisions, files changed, important outputs, errors, current state, and "
    "pending tasks. Be concise but keep concrete names, paths, and commands.\n\n"
    "Conversation:\n{transcript}"
)


def threshold():
    try:
        return int(os.environ.get("COMPACT_THRESHOLD", DEFAULT_THRESHOLD))
    except ValueError:
        return DEFAULT_THRESHOLD


def estimate_tokens(messages, system_prompt=""):
    return (len(json.dumps(messages, ensure_ascii=False)) + len(system_prompt)) // 4


def should_compact(session, system_prompt):
    messages = session.get("messages", [])
    if not messages:
        return False
    limit = threshold()
    return (
        session.get("last_tokens", 0) >= limit
        or estimate_tokens(messages, system_prompt) >= limit
    )


def format_transcript(messages):
    lines = []
    for msg in messages:
        role = msg["role"]
        content = msg["content"]
        if isinstance(content, str):
            lines.append(f"{role}: {content}")
            continue
        for block in content:
            kind = block.get("type")
            if kind == "text":
                lines.append(f"{role}: {block['text']}")
            elif kind == "tool_use":
                args = json.dumps(block.get("input", {}), ensure_ascii=False)
                lines.append(f"{role} tool_use: {block.get('name')}({args})")
            elif kind == "tool_result":
                result = str(block.get("content", ""))
                if len(result) > 4000:
                    result = result[:4000] + f"... ({len(result) - 4000} chars truncated)"
                lines.append(f"tool_result: {result}")
    return "\n\n".join(lines)


def compact(provider, session):
    messages = session.get("messages", [])
    if not messages:
        return False
    prompt = SUMMARY_PROMPT.format(transcript=format_transcript(messages))
    response = provider.call(
        [{"role": "user", "content": prompt}], SUMMARY_SYSTEM, []
    )
    record_usage(session, response.get("usage"))
    summary = "\n".join(
        block.get("text", "")
        for block in response.get("content", [])
        if block.get("type") == "text"
    ).strip()
    if not summary:
        raise ValueError("empty summary")
    messages[:] = [{"role": "user", "content": f"[Conversation summary]\n{summary}"}]
    session["last_tokens"] = estimate_tokens(messages)
    return True
