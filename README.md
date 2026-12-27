# nanocode

Minimal Claude Code alternative. A few small Python files, zero dependencies.

Built using Claude Code, then used to build itself.

![screenshot](screenshot.png)

## Features

- Full agentic loop with tool use and streaming responses
- Tools: `read`, `write`, `edit`, `glob`, `grep`, `bash`
- Cancel generation with `Esc` or `Ctrl+C`
- Double `Ctrl+C` at the prompt to exit
- Tool permissions (`/permissions` ask / allow all, or `--yolo`)
- Conversation history with `/compact` and auto-compaction
- Session save/restore
- Multiple providers with `/provider` selection
- Model picker with cached model list
- Reasoning level selection
- Skills from `~/.config/nanocode/skills` and `.nanocode/skills`
- Lifecycle hooks (`hooks.json`) with `/hooks` review and trust
- MCP stdio servers with dynamic tools and `/mcp` status
- AGENTS.md instruction loading (global, project root, and subdirectories)
- Fixed bottom input prompt and status line with model, reasoning, context usage, and token totals
- Colored terminal output

## Usage

```bash
export ANTHROPIC_API_KEY="your-key"
python nanocode.py
```

Pass `--yolo` to allow all tool executions without permission prompts:

```bash
python nanocode.py --yolo
```

### OpenRouter

Use [OpenRouter](https://openrouter.ai) to access any model:

```bash
export OPENROUTER_API_KEY="your-key"
python nanocode.py
```

To use a different model:

```bash
export OPENROUTER_API_KEY="your-key"
export MODEL="openai/gpt-5.2"
python nanocode.py
```

### Compatible APIs

Set `PROVIDER` explicitly to `anthropic`, `openai`, `openrouter`, or `opencode-go`.
Without `PROVIDER`, nanocode picks one from the available environment variables.

Anthropic-compatible (Messages API):

```bash
export PROVIDER=anthropic
export ANTHROPIC_API_KEY="your-key"
export ANTHROPIC_BASE_URL="https://your-endpoint"  # optional
export MODEL="your-model"
python nanocode.py
```

OpenAI-compatible (Chat Completions API):

```bash
export PROVIDER=openai
export OPENAI_API_KEY="your-key"
export OPENAI_BASE_URL="https://your-endpoint/v1"  # optional
export MODEL="your-model"
python nanocode.py
```

### Provider configuration

`~/.config/nanocode/provider.json` can hold multiple providers:

```json
{
  "active": "opencode-go",
  "providers": [
    {
      "id": "opencode-go",
      "name": "OpenCode Go",
      "type": "opencode-go",
      "api_key": "your-key"
    },
    {
      "id": "local-vllm",
      "name": "Local vLLM",
      "type": "openai-chat",
      "base_url": "http://localhost:8000/v1",
      "api_key": "not-needed",
      "default_model": "qwen3-coder"
    },
    {
      "id": "gateway",
      "name": "Anthropic Gateway",
      "type": "anthropic-messages",
      "base_url": "https://gateway.example.com",
      "api_key": "key",
      "auth": "bearer",
      "default_model": "claude-opus-4-5"
    }
  ]
}
```

Supported `type` values:

- `openai-chat` — OpenAI Chat Completions (`base_url + /chat/completions`)
- `anthropic-messages` — Anthropic Messages (`base_url + /v1/messages`)
- `openrouter` — OpenRouter Anthropic-compatible endpoint
- `opencode-go` — OpenCode Go endpoint and session headers

Optional entry fields: `base_url`, `models_url`, `auth` (`bearer` or `x-api-key`),
`headers`, `default_model`, `reasoning`, `enabled`. `api_key` is stored in the
provider entry; environment variables remain a fallback when it is empty.

### OpenCode Go

Uses OpenCode Go's OpenAI-compatible endpoint at
`https://opencode.ai/inference/go/openai/v1`. Put your key in the provider entry:

```json
{
  "id": "opencode-go",
  "name": "OpenCode Go",
  "type": "opencode-go",
  "api_key": "your-key"
}
```

Set `PROVIDER=opencode-go` explicitly if needed. Optional overrides:
`OPENCODE_GO_BASE_URL`, `OPENCODE_GO_MODELS_URL`, `MODEL`.
The model list is fetched from `https://opencode.ai/inference/go/v1/models`,
and requests include a stable `x-opencode-session` header per conversation.

Type `/` to open the command palette (arrow keys to move, Tab to complete, Enter to run).

## Commands

- `/provider` - Select the active provider by name
- `/models` - Arrow-key picker for model, then reasoning level (`off`, `low`, `medium`, `high`)
- `/permissions` - Choose global permission mode: `ask` or `allow all`
- `/hooks` - Review hooks and trust/untrust them (`t` trust, `u` untrust)
- `/mcp` - Show connected MCP servers and their tools
- `/skills` - List available skills and refresh the skill catalog
- `/compact` - Summarize and compact the conversation
- `/c` - Clear conversation
- `/help` - Show commands
- `/q` or `exit` - Quit

While a response is streaming, `Esc` or `Ctrl+C` cancels the response.
Press `Ctrl+C` twice at the prompt to exit.

Sessions are created on the first message and saved automatically under
`~/.config/nanocode/sessions/<uuid>/`:

- `session.json` - metadata (provider, model, reasoning, timestamps)
- `messages.json` - conversation history
- `usage.json` - message count, request count, and token usage

Resume the latest session for the current directory with `--continue`, or select a
specific session with `--resume <id>`:

```bash
python nanocode.py --continue
python nanocode.py --resume <session-uuid>
```

Provider, reasoning, API key, and model selection are stored in
`~/.config/nanocode/provider.json` and `~/.config/nanocode/models-cache.json`.
Tool permission mode is stored in `~/.config/nanocode/permissions.json` (`ask` or
`allow`; `--yolo` always allows).

- `REASONING` or `/models` chooses the reasoning level.
- `COMPACT_THRESHOLD` (tokens, default `100000`) tunes auto-compaction.
- Tool results are limited to `TOOL_OUTPUT_LINES` (default `400`) and
  `TOOL_OUTPUT_CHARS` (default `20000`); `BASH_TIMEOUT` defaults to `30` seconds.
- Failed API requests are retried `NANOCODE_RETRIES` times (default `3`).

## Tools

| Tool | Description |
|------|-------------|
| `read` | Read file with line numbers, offset/limit |
| `write` | Write content to file |
| `edit` | Replace string in file (must be unique) |
| `glob` | Find files by pattern, sorted by mtime |
| `grep` | Search files for regex |
| `bash` | Run shell command |
| `skill` | Load full instructions for an available skill by name |
| `mcp__<server>__<tool>` | Dynamic tools from MCP stdio servers |

## AGENTS.md

At startup, nanocode loads instructions into the system prompt from:

- `~/.config/nanocode/AGENTS.md` (global)
- `AGENTS.md` in the current directory and its parents up to the git root

More specific (closer to the current directory) files appear later in the prompt.
Files are capped at 32,000 characters each and 64,000 characters total.

## MCP

MCP servers are configured in:

- `~/.config/nanocode/mcp.json` (global)
- `<cwd>/.nanocode/mcp.json` (project, overrides same server name)

```json
{
  "servers": {
    "filesystem": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"],
      "env": {},
      "timeout": 30
    }
  }
}
```

`servers`, `mcpServers`, and `mcp` top-level keys are accepted. Only stdio servers
are supported. At startup nanocode performs the MCP initialize handshake,
fetches `tools/list`, and registers each tool as `mcp__<server>__<tool>` with its
`inputSchema`. Tool calls go through JSON-RPC `tools/call`.

In `ask` permission mode MCP tools require approval; `allow all` or `--yolo`
allows them automatically. `/mcp` shows connected servers, tools, and errors.

## Hooks

Hooks are configured in:

- `~/.config/nanocode/hooks.json` (global)
- `<cwd>/.nanocode/hooks.json` (project)

Hooks start **untrusted**. Run `/hooks`, select a hook, and press `t` to trust it
(or `u` to untrust). Trust is stored by hook-definition hash in
`~/.config/nanocode/trusted-hooks.json`; changing a hook makes it untrusted again.

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "^(bash|write|edit)$",
        "hooks": [
          {
            "type": "command",
            "command": "python3 .nanocode/hooks/guard.py",
            "timeout": 10
          }
        ]
      }
    ]
  }
}
```

Supported events: `SessionStart`, `UserPromptSubmit`, `PreToolUse`,
`PostToolUse`, `Stop`, `PreCompact`, `PostCompact`, `Interrupt`, `SessionEnd`.

Command hooks receive JSON on stdin (`session_id`, `cwd`, `hook_event_name`,
`model`, `provider`, `permission_mode`, plus event fields such as `prompt`,
`tool_name`, `tool_input`, `tool_result`, `last_assistant_message`).

- exit `0`: success; JSON on stdout may return `hookSpecificOutput`
  (`permissionDecision`, `permissionDecisionReason`, `updatedInput`,
  `additionalContext`), `decision: "block"` + `reason`, or `systemMessage`
- exit `2`: block; stderr is the reason
- other non-zero: warning only
- plain stdout on `SessionStart` / `UserPromptSubmit` is added as context

## Skills

Skills are reusable instruction packages discovered from:

- `~/.config/nanocode/skills/<name>/SKILL.md` (global)
- `<cwd>/.nanocode/skills/<name>/SKILL.md` (project, overrides global)

`SKILL.md` supports simple frontmatter:

```markdown
---
name: git-release
description: Create a release commit and tag
---

Detailed instructions...
```

Only the skill name and description are added to the system prompt. The model
loads the full instructions with the `skill` tool when relevant. `/skills`
lists discovered skills and refreshes the catalog.

## Example

```
────────────────────────────────────────
❯ what files are here?
────────────────────────────────────────

⏺ Glob(**/*.py)
  ⎿  nanocode.py

⏺ There's one Python file: nanocode.py
```

## License

MIT
