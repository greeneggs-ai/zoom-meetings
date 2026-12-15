"""Read Claude CLI JSON after any shell startup messages."""
import json
import sys


def result_text(completed):
    if completed.returncode:
        print(f"Claude failed (exit {completed.returncode}): {completed.stderr.strip()}", file=sys.stderr, flush=True)
        raise RuntimeError(f"Claude exited with status {completed.returncode}")
    for line in reversed(completed.stdout.splitlines()):
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(data, dict) or "result" not in data:
            continue
        if data.get("is_error") is True:
            raise RuntimeError("Claude reported an error result")
        return data["result"]
    raise ValueError("Claude returned no JSON object with a result key")
