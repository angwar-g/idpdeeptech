"""Verdicts of the edge check (verify_edges.py), stored next to each document.

4_verdicts.json holds one record per checked pair of actors and sentence:

    {"prompt_version": 1, "model": "claude-haiku-5-5", "unanswered": 0,
     "verdicts": {"<key>": {"a": ..., "b": ..., "v": "yes|list|no", "r": "place"}}}

"yes" keeps the edge; "list" (the two actors are only named in the same list)
and "no" (no relation, or an endpoint is not an actor) drop it. A record with
"by": "manual" was set by hand and is never asked again. An edge without a
record is kept: the check can only remove edges it has looked at.

clean_interactions.py applies the file, so cleaning can be repeated without
new LLM calls. This module makes no LLM call itself.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

VERDICTS_FILE = "4_verdicts.json"
KEEP = "yes"
VALID_VERDICTS = {"yes", "list", "no"}


def _norm(text: object) -> str:
    return " ".join(re.findall(r"\w+", str(text or "").lower()))


def edge_key(edge: dict) -> str:
    """Same key for both directions, every label and every page of one sentence."""
    pair = sorted((_norm(edge.get("source_actor")), _norm(edge.get("target_actor"))))
    text = "\x1f".join(pair + [_norm(edge.get("occurrence_sentence"))])
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def load_verdict_file(folder: Path | str = ".") -> dict:
    """The parsed file, or an empty structure. A broken file raises: silently
    ignoring it would bring dropped edges back."""
    path = Path(folder) / VERDICTS_FILE
    if not path.exists():
        return {"verdicts": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    data.setdefault("verdicts", {})
    return data


def unanswered(folder: Path | str) -> int:
    """Edges the last check got no usable answer for (0 without a file)."""
    return int(load_verdict_file(folder).get("unanswered") or 0)


def apply_verdicts(edges: list[dict], verdicts: dict) -> list[dict]:
    """Drop the edges whose record says "list" or "no"."""
    return [e for e in edges
            if verdicts.get(edge_key(e), {}).get("v", KEEP) == KEEP]
