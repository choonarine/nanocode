"""AGENTS.md discovery and loading"""

from pathlib import Path

from config import CONFIG_DIR

MAX_FILE_CHARS = 32_000
MAX_TOTAL_CHARS = 64_000


def find_agents_files(cwd=None):
    cwd = Path(cwd or Path.cwd()).resolve()
    paths = []
    global_file = CONFIG_DIR / "AGENTS.md"
    if global_file.is_file():
        paths.append(global_file)

    chain = []
    current = cwd
    while True:
        chain.append(current)
        if (current / ".git").exists():
            break
        if current.parent == current:
            break
        current = current.parent

    for directory in reversed(chain):
        path = directory / "AGENTS.md"
        if path.is_file() and path not in paths:
            paths.append(path)
    return paths


def load_agents_md(cwd=None):
    sections = []
    total = 0
    for path in find_agents_files(cwd):
        try:
            text = path.read_text(encoding="utf-8-sig")
        except OSError:
            continue
        text = text.strip()
        if not text:
            continue
        if len(text) > MAX_FILE_CHARS:
            text = text[:MAX_FILE_CHARS] + "\n... [truncated]"
        remaining = MAX_TOTAL_CHARS - total
        if remaining <= 0:
            sections.append("# AGENTS.md (truncated: total limit reached)")
            break
        if len(text) > remaining:
            text = text[:remaining] + "\n... [truncated]"
        section = f"# AGENTS.md ({path})\n{text}"
        sections.append(section)
        total += len(section)
    return "\n\n".join(sections)
