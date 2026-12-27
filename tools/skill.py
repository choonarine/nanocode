from skills import load_skills
from tool import Tool, register


class Skill(Tool):
    name = "skill"
    description = "Load full instructions for an available skill by name"
    params = {"name": "string"}

    def run(self, args):
        skills = load_skills()
        name = str(args.get("name", "")).strip()
        skill = skills.get(name)
        if not skill:
            available = ", ".join(skills) or "none"
            return f"error: unknown skill '{name}' (available: {available})"
        return (
            f"Skill: {skill['name']}\n"
            f"Description: {skill['description']}\n\n"
            f"{skill['body']}"
        )


register(Skill())
