import glob as globlib, re

from tool import Tool, register


class Grep(Tool):
    name = "grep"
    description = "Search files for regex pattern"
    params = {"pat": "string", "path": "string?"}

    def run(self, args):
        pattern = re.compile(args["pat"])
        hits = []
        for filepath in globlib.glob(args.get("path", ".") + "/**", recursive=True):
            try:
                for line_num, line in enumerate(open(filepath), 1):
                    if pattern.search(line):
                        hits.append(f"{filepath}:{line_num}:{line.rstrip()}")
            except Exception:
                pass
        return "\n".join(hits[:50]) or "none"


register(Grep())
