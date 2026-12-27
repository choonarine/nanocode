import os, subprocess

from tool import Tool, register
from ui import DIM, RESET, emit


class Bash(Tool):
    name = "bash"
    description = "Run shell command"
    params = {"cmd": "string"}

    def run(self, args):
        proc = subprocess.Popen(
            args["cmd"], shell=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True
        )
        timeout = float(os.environ.get("BASH_TIMEOUT", "30"))
        output_lines = []
        streamed = 0
        truncated = False
        buffered_chars = 0
        try:
            while True:
                line = proc.stdout.readline()
                if not line and proc.poll() is not None:
                    break
                if line:
                    if streamed < 200:
                        emit(f"  {DIM}│ {line.rstrip()}{RESET}")
                        streamed += 1
                    elif not truncated:
                        emit(f"  {DIM}│ ... (output truncated){RESET}")
                        truncated = True
                    if buffered_chars < 200_000:
                        output_lines.append(line)
                        buffered_chars += len(line)
                    elif not output_lines or output_lines[-1] != "\n... [truncated]\n":
                        output_lines.append("\n... [truncated]\n")
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            output_lines.append(f"\n(timed out after {timeout:g}s)")
        return "".join(output_lines).strip() or "(empty)"


register(Bash())
