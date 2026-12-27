"""Skill discovery and loading"""

from pathlib import Path

from config import SKILLS_DIR


def _parse_skill(path):
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return None
    meta = {}
    body = text
    if text.startswith("---"):
        lines = text.splitlines()
        if lines and lines[0].strip() == "---":
            end = None
            for idx in range(1, len(lines)):
                if lines[idx].strip() == "---":
                    end = idx
                    break
            if end is not None:
                for line in lines[1:end]:
                    if ":" in line:
                        key, value = line.split(":", 1)
                        meta[key.strip()] = value.strip().strip('"').strip("'")
                body = "\n".join(lines[end + 1 :]).strip()
    fallback_name = path.parent.name if path.name == "SKILL.md" else path.stem
    name = (meta.get("name") or fallback_name).strip()
    description = (meta.get("description") or "").strip()
    if not description:
        for line in body.splitlines():
            if line.strip():
                description = line.strip()[:120]
                break
    return {
        "name": name,
        "description": description,
        "body": body.strip(),
        "path": str(path),
    }


def _collect(directory, result):
    if not directory.is_dir():
        return
    for entry in sorted(directory.iterdir()):
        if entry.name.startswith("."):
            continue
        if entry.is_dir() and (entry / "SKILL.md").is_file():
            path = entry / "SKILL.md"
        elif entry.is_file() and entry.suffix.lower() == ".md":
            path = entry
        else:
            continue
        skill = _parse_skill(path)
        if skill and skill["name"]:
            result[skill["name"]] = skill


def load_skills(cwd=None):
    cwd = Path(cwd or Path.cwd())
    result = {}
    _collect(SKILLS_DIR, result)
    _collect(cwd / ".nanocode" / "skills", result)
    return dict(sorted(result.items()))


def catalog(skills):
    if not skills:
        return ""
    lines = [
        "Available skills (use the skill tool to load full instructions when relevant):"
    ]
    for name, skill in skills.items():
        lines.append(f"- {name}: {skill['description'] or '(no description)'}")
    return "\n".join(lines)
