"""Turn a raw API response into a field map: every JSON path, its type, how often it appears, and a sample."""
from __future__ import annotations

import json
from collections import OrderedDict
from typing import Any


def flatten(obj: Any, prefix: str = "", out: OrderedDict | None = None) -> OrderedDict:
    out = OrderedDict() if out is None else out
    if isinstance(obj, dict):
        for k, v in obj.items():
            flatten(v, f"{prefix}.{k}" if prefix else k, out)
    elif isinstance(obj, list):
        for v in obj[:60]:  # cap: enough to see variation
            flatten(v, f"{prefix}[]", out)
        if not obj:
            out.setdefault(prefix + "[]", {"types": set(), "count": 0, "sample": None})
    else:
        e = out.setdefault(prefix, {"types": set(), "count": 0, "sample": None})
        e["types"].add(type(obj).__name__)
        e["count"] += 1
        if e["sample"] in (None, "", 0) and obj not in (None, ""):
            e["sample"] = obj
    return out


def to_markdown(data: Any, only_under: str | None = None, max_sample: int = 70) -> str:
    rows = flatten(data)
    lines = ["| path | type | seen | sample |", "|---|---|---|---|"]
    for path, e in rows.items():
        if only_under and not path.startswith(only_under):
            continue
        s = json.dumps(e["sample"], ensure_ascii=False) if e["sample"] is not None else ""
        s = (s[:max_sample] + "…") if len(s) > max_sample else s
        s = s.replace("|", "\\|")
        lines.append(f"| `{path}` | {'/'.join(sorted(e['types']))} | {e['count']} | {s} |")
    return "\n".join(lines)
