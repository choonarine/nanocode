from tool import Tool, register


class Write(Tool):
    name = "write"
    description = "Write content to file"
    params = {"path": "string", "content": "string"}

    def run(self, args):
        with open(args["path"], "w") as f:
            f.write(args["content"])
        return "ok"


register(Write())
