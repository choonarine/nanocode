#!/usr/bin/env python3
"""nanocode - minimal claude code alternative"""

import argparse, os, queue, select as selectlib, sys, termios, threading, tty

import compact as compaction
import hooks
import instructions
import mcp
import skills
from config import (
    MODELS_CACHE_FILE,
    PROVIDER_ENV_KEYS,
    legacy_provider_entry,
    load_models_cache,
    load_permissions,
    load_provider_config,
    save_models_cache,
    save_permissions,
    save_provider_config,
)
from providers import CancelledError, make_provider, resolve_provider_kind
from session import (
    latest_session,
    load_session,
    new_session,
    record_usage,
    save_session,
)
from tools import get_tools, run_tool
from ui import (
    BLUE,
    BOLD,
    CYAN,
    DIM,
    GREEN,
    RED,
    RESET,
    YELLOW,
    StatusBar,
    clear_screen,
    discard_stream,
    emit,
    emit_stream,
    end_stream,
    format_status,
    hooks_menu,
    read_input,
    render_markdown,
    select,
    separator,
    transcript_mark,
)

COMMANDS = [
    ("/provider", "Select active provider"),
    ("/models", "Select model and reasoning level"),
    ("/permissions", "Set permission mode (ask / allow all)"),
    ("/hooks", "Review and trust hooks"),
    ("/mcp", "Show MCP servers and tools"),
    ("/skills", "List available skills"),
    ("/compact", "Summarize and compact conversation"),
    ("/c", "Clear conversation"),
    ("/help", "Show commands"),
    ("/q", "Quit"),
]

PROTECTED_TOOLS = {"bash", "write", "edit"}


def parse_args():
    parser = argparse.ArgumentParser(description="nanocode - minimal claude code alternative")
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--continue",
        dest="continue_",
        action="store_true",
        help="Resume the latest session for the current directory",
    )
    group.add_argument("--resume", metavar="ID", help="Resume a session by ID")
    parser.add_argument(
        "--yolo",
        action="store_true",
        help="Allow all tool executions without permission prompts",
    )
    return parser.parse_args()


def find_provider_entry(provider_config, provider_id):
    for entry in provider_config.get("providers", []):
        if entry.get("id") == provider_id:
            return entry
    return None


def model_for_entry(entry, models_cache):
    return (
        os.environ.get("MODEL")
        or models_cache["selected"].get(entry["id"])
        or entry.get("default_model")
    )


def reasoning_for_entry(entry):
    reasoning = os.environ.get("REASONING") or entry.get("reasoning")
    if isinstance(reasoning, str):
        reasoning = reasoning.lower() or None
    return reasoning


def build_provider(entry, models_cache):
    return make_provider(
        entry,
        model=model_for_entry(entry, models_cache),
        reasoning=reasoning_for_entry(entry),
    )


def default_entry_for_kind(kind):
    entry = legacy_provider_entry(kind)
    if entry is None:
        return None
    reasoning = os.environ.get("REASONING")
    if reasoning:
        entry["reasoning"] = reasoning
    return entry


def fetch_models(provider, cache):
    try:
        models = provider.list_models()
        if not models:
            raise ValueError("empty model list")
        cache["models"][provider.id] = models
        save_models_cache(cache)
        return models
    except Exception as err:
        cached = cache["models"].get(provider.id, [])
        if cached:
            emit(f"{DIM}Using cached models ({err}){RESET}")
            return cached
        raise


def refresh_status(bar, provider, session, system_prompt):
    session = session or {}
    limit = compaction.threshold()
    last = session.get("last_tokens", 0)
    percent = min(100, round(last * 100 / limit)) if limit else 0
    usage = session.get("usage", {})
    bar.update(
        format_status(
            provider.name,
            provider.model,
            provider.reasoning,
            percent,
            usage.get("total_tokens", 0),
            len(session.get("messages", [])),
            session.get("cwd", os.getcwd()),
        )
    )


def choose_model(provider, cache, session, provider_config):
    try:
        models = sorted(set(fetch_models(provider, cache)))
    except Exception as err:
        emit(f"{RED}⏺ Failed to fetch models: {err}{RESET}")
        return
    if provider.model not in models:
        models.insert(0, provider.model)
    idx = select(
        f"{provider.name} models", models, models.index(provider.model)
    )
    if idx is None:
        return
    selected = models[idx]
    provider.model = selected
    cache["selected"][provider.id] = selected
    save_models_cache(cache)
    if session is not None:
        session["provider"] = provider.id
        session["model"] = selected
    emit(f"{GREEN}⏺ Model set to {selected}{RESET}")

    levels = ["off", "low", "medium", "high"]
    current = (provider.reasoning or "default").lower()
    initial = levels.index(current) if current in levels else 0
    idx = select("Reasoning", levels, initial)
    if idx is not None:
        level = levels[idx]
        provider.reasoning = level
        if session is not None:
            session["reasoning"] = level
        entry = find_provider_entry(provider_config, provider.id)
        if entry is not None:
            entry["reasoning"] = level
        save_provider_config(provider_config)
        emit(f"{GREEN}⏺ Reasoning set to {level}{RESET}")
    if session is not None:
        save_session(session)


def configure_permissions(mode):
    labels = ["ask", "allow all"]
    current = 1 if mode == "allow" else 0
    idx = select("Permissions", labels, current)
    if idx is None:
        return mode
    selected = "allow" if idx == 1 else "ask"
    save_permissions(selected)
    emit(f"{GREEN}⏺ Permissions: {labels[idx]}{RESET}")
    return selected


def authorize_tool(name, mode, yolo):
    if (
        yolo
        or mode == "allow"
        or (name not in PROTECTED_TOOLS and not name.startswith("mcp__"))
    ):
        return True, mode
    choice = select(
        f"Allow {name}?",
        ["Allow once", "Allow all", "Deny"],
        0,
    )
    if choice == 1:
        save_permissions("allow")
        return True, "allow"
    return choice == 0, mode


def configure_hooks(cwd):
    entries = hooks.list_hooks(cwd)
    if not entries:
        emit(
            f"{DIM}No hooks configured. Add {hooks.HOOKS_FILE} "
            f"or .nanocode/hooks.json{RESET}"
        )
        return

    def toggle(index, trusted):
        entry = entries[index]
        if trusted:
            return hooks.trust_hook(entry)
        return hooks.untrust_hook(entry)

    hooks_menu(entries, toggle)
    trusted = sum(1 for entry in entries if entry.get("trusted"))
    emit(f"{GREEN}⏺ Hooks: {trusted}/{len(entries)} trusted{RESET}")


def run_stream(provider, messages, system_prompt, tools):
    q = queue.Queue()
    mark = transcript_mark()
    started = False

    def on_text(chunk):
        q.put(("text", chunk))

    def worker():
        try:
            response = provider.stream(messages, system_prompt, tools, on_text)
            q.put(("done", response))
        except CancelledError as err:
            q.put(("cancelled", err))
        except Exception as err:
            q.put(("error", err))

    threading.Thread(target=worker, daemon=True).start()
    fd = None
    old = None
    if sys.stdin.isatty():
        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        tty.setcbreak(fd)

    def cancel():
        provider.cancel()
        if started:
            discard_stream(mark)
        return None, True

    try:
        while True:
            try:
                kind, payload = q.get(timeout=0.05)
            except queue.Empty:
                kind = None
            if kind == "text":
                if not started:
                    started = True
                    emit_stream(f"\n{CYAN}⏺{RESET} ")
                emit_stream(render_markdown(payload))
                continue
            if kind == "done":
                if started:
                    emit_stream("\n")
                    end_stream()
                return payload, False
            if kind == "cancelled":
                if started:
                    discard_stream(mark)
                return None, True
            if kind == "error":
                if started:
                    discard_stream(mark)
                raise payload
            if fd is not None:
                ready = selectlib.select([fd], [], [], 0)[0]
                if ready:
                    data = os.read(fd, 64)
                    ctrl_c = b"\x03" in data
                    esc = b"\x1b" in data
                    if esc and (b"\x1b[" in data or b"\x1bO" in data):
                        esc = False
                    if ctrl_c or esc:
                        return cancel()
    except KeyboardInterrupt:
        return cancel()
    finally:
        if fd is not None:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)


def main():
    args = parse_args()
    provider_config = load_provider_config()
    models_cache = load_models_cache()
    if not MODELS_CACHE_FILE.exists():
        save_models_cache(models_cache)

    entries = provider_config.setdefault("providers", [])
    env_provider = os.environ.get("PROVIDER", "").strip()
    requested_id = env_provider or provider_config.get("active")
    entry = next(
        (item for item in entries if item.get("id") == requested_id), None
    )
    if entry is None and env_provider:
        entry = default_entry_for_kind(env_provider)
        if entry is not None:
            entries = [
                item for item in entries if item.get("id") != entry["id"]
            ]
            entries.append(entry)
            provider_config["providers"] = entries
    if entry is None and entries:
        entry = entries[0]
    if entry is None:
        kind = resolve_provider_kind()
        entry = default_entry_for_kind(kind) or default_entry_for_kind(
            "anthropic"
        )
        entries.append(entry)
        provider_config["providers"] = entries
    if provider_config.get("active") != entry["id"]:
        provider_config["active"] = entry["id"]
    save_provider_config(provider_config)
    provider = build_provider(entry, models_cache)

    cwd = os.getcwd()
    session = None
    resume_note = None
    if args.resume:
        try:
            session = load_session(args.resume)
        except Exception as err:
            emit(f"{RED}⏺ {err}{RESET}")
            return
        resume_note = f"{DIM}Resumed session {session['id']}{RESET}"
    elif args.continue_:
        session = latest_session(cwd)
        if session:
            resume_note = (
                f"{DIM}Resumed session {session['id']} "
                f"({len(session['messages'])} messages){RESET}"
            )
        else:
            resume_note = f"{DIM}No saved session for this directory.{RESET}"
    if session is not None:
        if provider.reasoning is None and session.get("reasoning"):
            provider.reasoning = session["reasoning"]
        session["provider"] = provider.id
        session["model"] = provider.model
        session["reasoning"] = provider.reasoning
        provider.session_id = f"ses_{session['id']}"
    messages = session["messages"] if session is not None else []

    permissions = load_permissions()
    base_system_prompt = f"Concise coding assistant. cwd: {cwd}"
    hook_contexts = []

    def make_system_prompt():
        parts = [base_system_prompt]
        agents_md = instructions.load_agents_md(cwd)
        if agents_md:
            parts.append(f"Instructions from AGENTS.md:\n\n{agents_md}")
        catalog = skills.catalog(skills.load_skills(cwd))
        if catalog:
            parts.append(catalog)
        if hook_contexts:
            parts.append("Hook context:\n" + "\n\n".join(hook_contexts))
        return "\n\n".join(parts)

    system_prompt = make_system_prompt()

    def hook_payload(event, **extra):
        return {
            "session_id": session["id"] if session is not None else None,
            "cwd": cwd,
            "hook_event_name": event,
            "model": provider.model,
            "provider": provider.id,
            "permission_mode": permissions,
            **extra,
        }

    def handle_hook_result(result):
        nonlocal system_prompt
        if not result:
            return
        changed = False
        for context in result.contexts:
            if context and context not in hook_contexts:
                hook_contexts.append(context)
                changed = True
        if changed:
            system_prompt = make_system_prompt()
        for message in result.system_messages:
            if message:
                emit(f"{YELLOW}{message}{RESET}")

    def compact_with_hooks(trigger):
        pre = hooks.run_event(
            "PreCompact",
            hook_payload("PreCompact", trigger=trigger),
            cwd,
            matcher_value=trigger,
        )
        handle_hook_result(pre)
        if pre.blocked:
            emit(
                f"{YELLOW}⏺ Compact blocked by hook: "
                f"{pre.reason or 'blocked'}{RESET}"
            )
            return False
        compaction.compact(provider, session)
        save_session(session)
        post = hooks.run_event(
            "PostCompact",
            hook_payload("PostCompact", trigger=trigger),
            cwd,
            matcher_value=trigger,
        )
        handle_hook_result(post)
        return True

    mcp_manager = mcp.MCPManager(cwd)
    mcp_manager.start()

    clear_screen()
    bar = StatusBar()
    bar.start()
    exit_armed = False

    try:
        emit(
            f"{BOLD}nanocode{RESET} | {DIM}{provider.model} ({provider.name}) | {cwd}{RESET}\n"
        )
        if resume_note:
            emit(resume_note)
        for server_name, info in mcp_manager.servers.items():
            if info["connected"]:
                emit(
                    f"{DIM}MCP: {server_name} "
                    f"({len(info['tools'])} tools){RESET}"
                )
            else:
                emit(
                    f"{YELLOW}MCP {server_name}: {info['error']}{RESET}"
                )
        start_source = "resume" if session is not None else "startup"
        handle_hook_result(
            hooks.run_event(
                "SessionStart",
                hook_payload("SessionStart", source=start_source),
                cwd,
            )
        )
        untrusted = [
            entry for entry in hooks.list_hooks(cwd) if not entry["trusted"]
        ]
        if untrusted:
            emit(
                f"{DIM}{len(untrusted)} untrusted hook(s). "
                f"Run /hooks and press t to trust.{RESET}"
            )
        refresh_status(bar, provider, session, system_prompt)

        while True:
            try:
                refresh_status(bar, provider, session, system_prompt)
                user_input = read_input(
                    COMMANDS, f"{BOLD}{BLUE}❯{RESET} "
                ).strip()
            except KeyboardInterrupt:
                if exit_armed:
                    break
                exit_armed = True
                emit(f"{DIM}Press Ctrl+C again to exit.{RESET}")
                continue
            except EOFError:
                break
            if not user_input:
                continue
            exit_armed = False
            emit(separator())
            emit(f"{BOLD}{BLUE}❯{RESET} {user_input}")

            try:
                if user_input in ("/q", "exit"):
                    break
                if user_input == "/help":
                    for name, desc in COMMANDS:
                        emit(
                            f"  {BOLD}{name:<12}{RESET} {DIM}{desc}{RESET}"
                        )
                    continue
                if user_input == "/permissions":
                    permissions = configure_permissions(permissions)
                    continue
                if user_input == "/hooks":
                    configure_hooks(cwd)
                    continue
                if user_input == "/mcp":
                    if not mcp_manager.servers:
                        emit(
                            f"{DIM}No MCP servers configured. "
                            f"Add {mcp.MCP_FILE} or .nanocode/mcp.json"
                            f"{RESET}"
                        )
                    else:
                        for server_name, info in mcp_manager.servers.items():
                            if info["connected"]:
                                tools = (
                                    ", ".join(info["tools"]) or "(no tools)"
                                )
                                emit(
                                    f"  {BOLD}{server_name}{RESET}  "
                                    f"{DIM}connected: {tools}{RESET}"
                                )
                            else:
                                emit(
                                    f"  {BOLD}{server_name}{RESET}  "
                                    f"{RED}error: {info['error']}{RESET}"
                                )
                    continue
                if user_input == "/skills":
                    available = skills.load_skills(cwd)
                    system_prompt = make_system_prompt()
                    if available:
                        for name, skill in available.items():
                            emit(
                                f"  {BOLD}{name}{RESET}  "
                                f"{DIM}{skill['description']}{RESET}"
                            )
                            emit(f"    {DIM}{skill['path']}{RESET}")
                    else:
                        emit(
                            f"{DIM}No skills found. Add SKILL.md under "
                            f"{skills.SKILLS_DIR} or .nanocode/skills.{RESET}"
                        )
                    continue
                if user_input == "/c":
                    if session is not None:
                        session["messages"].clear()
                        session["last_tokens"] = 0
                        save_session(session)
                    emit(f"{GREEN}⏺ Cleared conversation{RESET}")
                    continue
                if user_input == "/compact":
                    if session is None or not session["messages"]:
                        emit(f"{DIM}⏺ Nothing to compact{RESET}")
                        continue
                    try:
                        if compact_with_hooks("manual"):
                            emit(f"{GREEN}⏺ Compacted conversation{RESET}")
                    except Exception as err:
                        emit(f"{RED}⏺ Compact failed: {err}{RESET}")
                    continue
                if user_input == "/provider":
                    selectable = provider_config.get("providers", [])
                    labels = [
                        entry.get("name") or entry.get("id")
                        for entry in selectable
                    ]
                    current = next(
                        (
                            index
                            for index, entry in enumerate(selectable)
                            if entry.get("id") == provider.id
                        ),
                        0,
                    )
                    idx = select("Providers", labels, current)
                    if idx is not None:
                        new_entry = selectable[idx]
                        provider_config["active"] = new_entry["id"]
                        save_provider_config(provider_config)
                        provider = build_provider(new_entry, models_cache)
                        if session is not None:
                            provider.session_id = f"ses_{session['id']}"
                            session["provider"] = provider.id
                            session["model"] = provider.model
                            session["reasoning"] = provider.reasoning
                            save_session(session)
                        emit(
                            f"{GREEN}⏺ Provider set to {provider.name}{RESET}"
                        )
                    continue
                if user_input == "/models":
                    choose_model(provider, models_cache, session, provider_config)
                    continue
                if user_input.startswith("/"):
                    emit(f"{RED}⏺ Unknown command: {user_input}{RESET}")
                    continue

                prompt_hook = hooks.run_event(
                    "UserPromptSubmit",
                    hook_payload("UserPromptSubmit", prompt=user_input),
                    cwd,
                )
                handle_hook_result(prompt_hook)
                if prompt_hook.blocked:
                    emit(
                        f"{RED}⏺ Hook blocked prompt: "
                        f"{prompt_hook.reason or 'blocked by hook'}{RESET}"
                    )
                    continue

                if session is None:
                    session = new_session(
                        provider.id, provider.model, provider.reasoning
                    )
                    provider.session_id = f"ses_{session['id']}"
                    messages = session["messages"]
                messages.append({"role": "user", "content": user_input})
                save_session(session)

                # agentic loop: keep calling API until no more tool calls
                stop_continues = 0
                while True:
                    if compaction.should_compact(session, system_prompt):
                        emit(f"{DIM}⏺ Auto-compacting context...{RESET}")
                        try:
                            compact_with_hooks("auto")
                        except Exception as err:
                            emit(f"{RED}⏺ Auto-compact failed: {err}{RESET}")

                    response, cancelled = run_stream(
                        provider, messages, system_prompt, get_tools()
                    )
                    if cancelled:
                        handle_hook_result(
                            hooks.run_event(
                                "Interrupt",
                                hook_payload("Interrupt", reason="user"),
                                cwd,
                            )
                        )
                        emit(f"\n{DIM}⏺ Cancelled{RESET}")
                        messages.append(
                            {
                                "role": "assistant",
                                "content": [
                                    {"type": "text", "text": "[Cancelled]"}
                                ],
                            }
                        )
                        save_session(session)
                        break

                    content_blocks = response.get("content", [])
                    usage = response.get("usage") or {}
                    record_usage(session, usage)
                    tokens = usage.get("input_tokens", 0) + usage.get(
                        "output_tokens", 0
                    )
                    session["last_tokens"] = tokens or compaction.estimate_tokens(
                        messages, system_prompt
                    )
                    tool_results = []

                    for block in content_blocks:
                        if block["type"] != "tool_use":
                            continue
                        tool_name = block["name"]
                        tool_args = block["input"]
                        arg_preview = str(list(tool_args.values())[0])[:50]
                        display_name = (
                            tool_name
                            if tool_name.startswith("mcp__")
                            else tool_name.capitalize()
                        )
                        emit(
                            f"\n{GREEN}⏺ {display_name}{RESET}"
                            f"({DIM}{arg_preview}{RESET})"
                        )

                        pre_hook = hooks.run_event(
                            "PreToolUse",
                            hook_payload(
                                "PreToolUse",
                                tool_name=tool_name,
                                tool_input=tool_args,
                                tool_use_id=block["id"],
                            ),
                            cwd,
                            matcher_value=tool_name,
                        )
                        handle_hook_result(pre_hook)
                        if pre_hook.blocked:
                            result = (
                                f"error: {pre_hook.reason or 'blocked by hook'}"
                            )
                        else:
                            if isinstance(pre_hook.updated_input, dict):
                                tool_args = pre_hook.updated_input
                                block["input"] = tool_args
                            allowed, permissions = authorize_tool(
                                tool_name, permissions, args.yolo
                            )
                            if not allowed:
                                result = f"error: permission denied for {tool_name}"
                            else:
                                result = run_tool(tool_name, tool_args)
                                post_hook = hooks.run_event(
                                    "PostToolUse",
                                    hook_payload(
                                        "PostToolUse",
                                        tool_name=tool_name,
                                        tool_input=tool_args,
                                        tool_use_id=block["id"],
                                        tool_result=result,
                                    ),
                                    cwd,
                                    matcher_value=tool_name,
                                )
                                handle_hook_result(post_hook)
                                if post_hook.blocked:
                                    result = (
                                        post_hook.reason
                                        or "tool result blocked by hook"
                                    )

                        result_lines = result.split("\n")
                        preview = result_lines[0][:60]
                        if len(result_lines) > 1:
                            preview += f" ... +{len(result_lines) - 1} lines"
                        elif len(result_lines[0]) > 60:
                            preview += "..."
                        emit(f"  {DIM}⎿  {preview}{RESET}")

                        tool_results.append(
                            {
                                "type": "tool_result",
                                "tool_use_id": block["id"],
                                "content": result,
                            }
                        )

                    messages.append(
                        {"role": "assistant", "content": content_blocks}
                    )

                    if not tool_results:
                        last_text = "\n".join(
                            block.get("text", "")
                            for block in content_blocks
                            if block.get("type") == "text"
                        )
                        stop_hook = hooks.run_event(
                            "Stop",
                            hook_payload(
                                "Stop",
                                last_assistant_message=last_text,
                                stop_hook_active=stop_continues > 0,
                            ),
                            cwd,
                        )
                        handle_hook_result(stop_hook)
                        if stop_hook.blocked and stop_continues < 3:
                            reason = stop_hook.reason or "Continue working."
                            messages.append({"role": "user", "content": reason})
                            stop_continues += 1
                            save_session(session)
                            continue
                        if stop_hook.blocked:
                            emit(
                                f"{YELLOW}⏺ Stop hook blocked repeatedly; "
                                f"ending turn{RESET}"
                            )
                        save_session(session)
                        break
                    messages.append({"role": "user", "content": tool_results})
                    save_session(session)

                emit()
            except KeyboardInterrupt:
                emit(f"\n{DIM}⏺ Cancelled{RESET}")
                continue
            except Exception as err:
                emit(f"{RED}⏺ Error: {err}{RESET}")
                continue
    finally:
        try:
            end_hook = hooks.run_event(
                "SessionEnd",
                hook_payload("SessionEnd", reason="other"),
                cwd,
            )
            for message in end_hook.system_messages:
                if message:
                    emit(f"{YELLOW}{message}{RESET}")
        except Exception:
            pass
        try:
            mcp_manager.close()
        except Exception:
            pass
        bar.stop()
        if session is not None:
            session["provider"] = provider.id
            session["model"] = provider.model
            session["reasoning"] = provider.reasoning
            save_session(session)
            emit(f"\n{DIM}Session saved: {session['id']}{RESET}")
            emit(
                f"{DIM}Resume with: python nanocode.py --continue "
                f"or --resume {session['id']}{RESET}"
            )


if __name__ == "__main__":
    main()
