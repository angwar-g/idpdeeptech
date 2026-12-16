"""Tests for writing combined_*.json in parts below the GitHub file limit.
Pure Python, no network.

    python -m pytest pipeline/tests/test_combined_split.py
"""
import json
import sys
import tempfile
from pathlib import Path

PIPELINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PIPELINE))

import merge_all as M  # noqa: E402


def _records(n, kind="node"):
    # Mixed scripts so the UTF-8 byte size differs from the character count.
    return [{"canonical_actor_key": f"{kind}_{i}", "entity": f"Akteur {i} 量子 Ü ç",
             "note": "x" * (i % 17)} for i in range(n)]


def _dump(data):
    return json.dumps(data, indent=2, ensure_ascii=False)


def _read_list(directory, manifest, kind):
    out = []
    for name in manifest[kind]["files"]:
        out.extend(json.loads((directory / name).read_text(encoding="utf-8")))
    return out


def test_below_limit_writes_single_unchanged_file():
    items = _records(20)
    parts = M.split_combined("nodes", items, limit=10**9)
    assert parts == [("combined_nodes.json", _dump(items))]


def test_split_round_trip_keeps_order_and_limit():
    items = _records(500)
    total = len(_dump(items).encode("utf-8"))
    limit = int(total * 0.4)  # needs 3 parts
    parts = M.split_combined("nodes", items, limit=limit)
    assert [name for name, _ in parts] == [
        "combined_nodes.part1.json", "combined_nodes.part2.json", "combined_nodes.part3.json"]
    joined = []
    for _name, text in parts:
        assert len(text.encode("utf-8")) <= limit
        chunk = json.loads(text)
        assert isinstance(chunk, list) and chunk
        assert text == _dump(chunk)  # same formatting as the single file
        joined.extend(chunk)
    assert joined == items


def test_parts_are_roughly_equal():
    items = _records(1000)
    total = len(_dump(items).encode("utf-8"))
    parts = M.split_combined("edges", items, limit=int(total * 0.6))
    sizes = [len(t.encode("utf-8")) for _, t in parts]
    assert len(sizes) == 2
    assert min(sizes) > 0.8 * max(sizes)


def test_limit_is_measured_in_utf8_bytes():
    items = [{"entity": "量子" * 50} for _ in range(40)]
    text = _dump(items)
    chars, size = len(text), len(text.encode("utf-8"))
    assert chars < size
    parts = M.split_combined("nodes", items, limit=chars)  # fits by chars, not bytes
    assert len(parts) > 1
    assert all(len(t.encode("utf-8")) <= chars for _, t in parts)
    assert [x for _, t in parts for x in json.loads(t)] == items


def test_single_record_over_limit_raises():
    items = [{"entity": "x" * 1000}, {"entity": "y"}]
    try:
        M.split_combined("nodes", items, limit=200)
    except ValueError:
        return
    raise AssertionError("expected ValueError")


def test_write_combined_manifest_and_non_ascii_round_trip():
    nodes, edges = _records(300), _records(40, kind="edge")
    limit = int(len(_dump(nodes).encode("utf-8")) * 0.6)
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp)
        manifest = M.write_combined(out, {"nodes": nodes, "edges": edges}, limit=limit)
        on_disk = json.loads((out / M.COMBINED_MANIFEST).read_text(encoding="utf-8"))
        assert on_disk == manifest
        assert manifest["nodes"]["files"] == ["combined_nodes.part1.json",
                                              "combined_nodes.part2.json"]
        assert manifest["edges"]["files"] == ["combined_edges.json"]
        assert manifest["nodes"]["count"] == 300 and manifest["edges"]["count"] == 40
        assert _read_list(out, manifest, "nodes") == nodes
        assert _read_list(out, manifest, "edges") == edges
        assert "量子" in (out / "combined_nodes.part1.json").read_text(encoding="utf-8")


def test_version_changes_with_content_only():
    nodes, edges = _records(30), _records(5, kind="edge")
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp)
        v1 = M.write_combined(out, {"nodes": nodes, "edges": edges})["version"]
        v2 = M.write_combined(out, {"nodes": nodes, "edges": edges})["version"]
        v3 = M.write_combined(out, {"nodes": nodes[:-1], "edges": edges})["version"]
    assert v1 == v2 != v3


def test_stale_files_removed_and_unrelated_files_kept():
    nodes, edges = _records(300), _records(40, kind="edge")
    total = len(_dump(nodes).encode("utf-8"))
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp)
        unrelated = ["merge_report.json", "combined_nodes.backup.json",
                     "combined_other.json", "my_combined_nodes.json"]
        for name in unrelated:
            (out / name).write_text("{}", encoding="utf-8")

        # single -> 3 parts: the unsplit file goes
        M.write_combined(out, {"nodes": nodes, "edges": edges})
        assert (out / "combined_nodes.json").exists()
        M.write_combined(out, {"nodes": nodes, "edges": edges}, limit=int(total * 0.4))
        names = {p.name for p in out.iterdir()}
        assert "combined_nodes.json" not in names
        assert {"combined_nodes.part1.json", "combined_nodes.part2.json",
                "combined_nodes.part3.json"} <= names

        # 3 parts -> 2 parts: the surplus part goes
        m = M.write_combined(out, {"nodes": nodes, "edges": edges}, limit=int(total * 0.6))
        names = {p.name for p in out.iterdir()}
        assert len(m["nodes"]["files"]) == 2
        assert "combined_nodes.part3.json" not in names

        # parts -> single: all parts go
        M.write_combined(out, {"nodes": nodes, "edges": edges})
        names = {p.name for p in out.iterdir()}
        assert not any(".part" in n and n.startswith("combined_nodes") for n in names)
        assert {"combined_nodes.json", "combined_edges.json", M.COMBINED_MANIFEST} <= names
        assert set(unrelated) <= names


def test_publish_copies_listed_files_and_removes_stale():
    nodes, edges = _records(300), _records(40, kind="edge")
    limit = int(len(_dump(nodes).encode("utf-8")) * 0.6)
    with tempfile.TemporaryDirectory() as tmp:
        out, pub = Path(tmp) / "out", Path(tmp) / "docs" / "data"
        out.mkdir()
        pub.mkdir(parents=True)
        (pub / "combined_nodes.json").write_text("[]", encoding="utf-8")
        (pub / "combined_nodes.part3.json").write_text("[]", encoding="utf-8")
        (pub / "keep.txt").write_text("", encoding="utf-8")
        manifest = M.write_combined(out, {"nodes": nodes, "edges": edges}, limit=limit)
        (out / "merge_report.json").write_text("{}", encoding="utf-8")
        M.publish_to_ui(out, pub)
        assert sorted(p.name for p in pub.iterdir()) == sorted([
            "combined_nodes.part1.json", "combined_nodes.part2.json",
            "combined_edges.json", M.COMBINED_MANIFEST, "keep.txt"])
        assert json.loads((pub / M.COMBINED_MANIFEST).read_text(encoding="utf-8")) == manifest
        assert _read_list(pub, manifest, "nodes") == nodes


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"PASS {name}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}: {exc!r}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
