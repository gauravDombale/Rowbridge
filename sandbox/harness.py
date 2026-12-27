"""Runs one untrusted transform inside the locked, one-shot container."""

import json
import resource
import sys
from typing import Any

resource.setrlimit(resource.RLIMIT_CPU, (5, 5))
job = json.load(sys.stdin)
scope: dict[str, Any] = {}
exec(compile(job["code"], "transform.py", "exec"), scope)
fn = scope["transform"]
out: list[dict[str, str | None]] = []
for values in job["rows"]:
    try:
        r = fn(values)
        ok = r is None or isinstance(r, str)
        out.append({"value": r if ok else None, "error": None if ok else "not_a_string"})
    except Exception as exc:
        out.append({"value": None, "error": type(exc).__name__})
assert sys.__stdout__ is not None
sys.__stdout__.write(json.dumps(out))
