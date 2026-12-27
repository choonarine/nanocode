from tool import Tool, register


class Read(Tool):
    name = "read"
    description = "Read file with line numbers (file path, not directory)"
    params = {"path": "string", "offset": "number?", "limit": "number?"}

    def run(self, args):
        lines = open(args["path"]).readlines()
        offset = args.get("offset", 0)
        limit = args.get("limit", 400)
        limit = max(1, min(int(limit), 1000))
        selected = lines[offset : offset + limit]
        output = "".join(
            f"{offset + idx + 1:4}| {line}" for idx, line in enumerate(selected)
        )
        remaining = len(lines) - (offset + len(selected))
        if remaining > 0:
            output += (
                f"\n... ({remaining} more lines; "
                f"use offset={offset + len(selected)})"
            )
        return output


register(Read())
