"""Phase 2: merge_all.compute_layout is identical across processes / hash seeds."""

import json
import os
import subprocess
import sys
from pathlib import Path

PIPELINE = Path(__file__).resolve().parent.parent

SCRIPT = r"""
import json, sys
sys.path.insert(0, %r)
import merge_all
nodes = [{"canonical_actor_key": f"actor_{c}_{i}"} for c in range(12) for i in range(2 + c %% 4)]
nodes += [{"canonical_actor_key": f"single_{i}"} for i in range(15)]
edges = []
for c in range(12):
    members = [n["canonical_actor_key"] for n in nodes if n["canonical_actor_key"].startswith(f"actor_{c}_")]
    for a, b in zip(members, members[1:]):
        edges.append({"source_actor_key": a, "target_actor_key": b, "occurrence_count": 1 + c})
    edges.append({"source_actor_key": members[-1], "target_actor_key": members[0], "occurrence_count": 2})
pos = merge_all.compute_layout(nodes, edges)
print(json.dumps(pos, sort_keys=True))
""" % str(PIPELINE)


def _run(seed: str) -> dict:
    env = dict(os.environ, PYTHONHASHSEED=seed)
    out = subprocess.run([sys.executable, "-c", SCRIPT], env=env, capture_output=True, text=True, check=True)
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_layout_is_deterministic_across_hash_seeds():
    a, b, c = _run("1"), _run("2"), _run("12345")
    assert a and a == b == c
    assert len(a) == sum(2 + c % 4 for c in range(12)) + 15
