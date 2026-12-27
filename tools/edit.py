from tool import Tool, register


class Edit(Tool):
    name = "edit"
    description = "Replace old with new in file (old must be unique unless all=true)"
    params = {"path": "string", "old": "string", "new": "string", "all": "boolean?"}

    def run(self, args):
        text = open(args["path"]).read()
        old, new = args["old"], args["new"]
        if old not in text:
            return "error: old_string not found"
        count = text.count(old)
        if not args.get("all") and count > 1:
            return f"error: old_string appears {count} times, must be unique (use all=true)"
        replacement = (
            text.replace(old, new) if args.get("all") else text.replace(old, new, 1)
        )
        with open(args["path"], "w") as f:
            f.write(replacement)
        return "ok"


register(Edit())
