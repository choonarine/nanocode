"""Tool base class and registry"""

import os

TOOLS = {}

DEFAULT_OUTPUT_CHARS = 20_000
DEFAULT_OUTPUT_LINES = 400


def truncate_output(text):
    try:
        max_chars = int(os.environ.get("TOOL_OUTPUT_CHARS", DEFAULT_OUTPUT_CHARS))
    except ValueError:
        max_chars = DEFAULT_OUTPUT_CHARS
    try:
        max_lines = int(os.environ.get("TOOL_OUTPUT_LINES", DEFAULT_OUTPUT_LINES))
    except ValueError:
        max_lines = DEFAULT_OUTPUT_LINES
    lines = text.splitlines()
    if max_lines > 0 and len(lines) > max_lines:
        head = max_lines // 2
        tail = max_lines - head
        omitted = len(lines) - max_lines
        text = (
            "\n".join(lines[:head])
            + f"\n... [{omitted} lines truncated] ...\n"
            + "\n".join(lines[-tail:])
        )
    if max_chars > 0 and len(text) > max_chars:
        head = max_chars // 2
        tail = max_chars - head
        omitted = len(text) - max_chars
        text = (
            text[:head]
            + f"\n... [{omitted} chars truncated] ...\n"
            + text[-tail:]
        )
    return text


class Tool:
    name = ""
    description = ""
    params = {}  # parameter name -> JSON type, "?" suffix marks optional

    def schema(self):
        properties = {}
        required = []
        for param_name, param_type in self.params.items():
            is_optional = param_type.endswith("?")
            base_type = param_type.rstrip("?")
            properties[param_name] = {
                "type": "integer" if base_type == "number" else base_type
            }
            if not is_optional:
                required.append(param_name)
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": {
                "type": "object",
                "properties": properties,
                "required": required,
            },
        }

    def run(self, args):
        raise NotImplementedError


def register(tool):
    TOOLS[tool.name] = tool


def get_tools():
    return list(TOOLS.values())


def run_tool(name, args):
    try:
        return truncate_output(str(TOOLS[name].run(args)))
    except Exception as err:
        return f"error: {err}"
