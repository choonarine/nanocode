import glob as globlib, os

from tool import Tool, register


class Glob(Tool):
    name = "glob"
    description = "Find files by pattern, sorted by mtime"
    params = {"pat": "string", "path": "string?"}

    def run(self, args):
        pattern = (args.get("path", ".") + "/" + args["pat"]).replace("//", "/")
        files = globlib.glob(pattern, recursive=True)
        files = sorted(
            files,
            key=lambda f: os.path.getmtime(f) if os.path.isfile(f) else 0,
            reverse=True,
        )
        return "\n".join(files) or "none"


register(Glob())
