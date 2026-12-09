"""Token-usage accounting in llm_client.py and tools/sum_llm_usage.py.

No network: the Anthropic client, the Cloudflare response and litellm are
all faked.
"""

import asyncio
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

PIPELINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PIPELINE))
sys.path.insert(0, str(PIPELINE / "tools"))

import llm_client  # noqa: E402
import sum_llm_usage  # noqa: E402


# --------------------------------------------------------------------------
# Fakes
# --------------------------------------------------------------------------

class _Block:
    def __init__(self, text):
        self.type = "text"
        self.text = text


class _Response:
    def __init__(self, text="ok", usage=None, stop_reason="end_turn"):
        self.content = [_Block(text)]
        self.stop_reason = stop_reason
        self.usage = usage


class _FakeMessages:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = 0

    async def create(self, **kwargs):
        self.calls += 1
        item = self._responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


class _FakeClient:
    def __init__(self, responses):
        self.messages = _FakeMessages(responses)


def _usage(**kw):
    return types.SimpleNamespace(**kw)


@pytest.fixture(autouse=True)
def clean_usage(monkeypatch):
    llm_client.reset_usage()
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    for name in ("LLM_EFFORT", "LLM_MAX_TOKENS", "LLM_USAGE_LOG"):
        monkeypatch.delenv(name, raising=False)
    yield
    llm_client.reset_usage()


def _use_fake_anthropic(monkeypatch, responses):
    client = _FakeClient(responses)
    monkeypatch.setattr(llm_client, "_get_anthropic_client", lambda: client)
    return client


# --------------------------------------------------------------------------
# Anthropic accumulation
# --------------------------------------------------------------------------

def test_anthropic_usage_accumulates(monkeypatch):
    _use_fake_anthropic(monkeypatch, [
        _Response("a", _usage(input_tokens=100, output_tokens=20,
                              cache_creation_input_tokens=50,
                              cache_read_input_tokens=0)),
        _Response("b", _usage(input_tokens=10, output_tokens=5,
                              cache_creation_input_tokens=None,
                              cache_read_input_tokens=40)),
        _Response("c", _usage(input_tokens=1, output_tokens=2)),  # no cache fields
    ])

    async def run():
        return [await llm_client.complete("p", max_tokens=100) for _ in range(3)]

    assert asyncio.run(run()) == ["a", "b", "c"]
    u = llm_client.get_usage()
    assert u["calls"] == 3
    assert u["input_tokens"] == 111
    assert u["output_tokens"] == 27
    assert u["cache_creation_input_tokens"] == 50
    assert u["cache_read_input_tokens"] == 40
    assert u["calls_without_usage"] == 0
    assert u["failed_attempts"] == 0
    assert u["provider"] == "anthropic"
    assert u["model"] == "test-model"


def test_anthropic_missing_usage_counts_call_only(monkeypatch):
    _use_fake_anthropic(monkeypatch, [_Response("x", usage=None)])
    assert asyncio.run(llm_client.complete("p")) == "x"
    u = llm_client.get_usage()
    assert u["calls"] == 1
    assert u["input_tokens"] == 0 and u["output_tokens"] == 0
    assert u["calls_without_usage"] == 1
    assert llm_client.format_usage_line().endswith(" calls_without_usage=1")


def test_anthropic_refusal_still_counted(monkeypatch):
    _use_fake_anthropic(monkeypatch, [
        _Response("", _usage(input_tokens=7, output_tokens=1), stop_reason="refusal"),
    ])
    with pytest.raises(RuntimeError, match="refused"):
        asyncio.run(llm_client.complete("p"))
    u = llm_client.get_usage()
    assert u["calls"] == 1 and u["input_tokens"] == 7


def test_anthropic_exception_is_failed_attempt_not_call(monkeypatch):
    _use_fake_anthropic(monkeypatch, [
        ValueError("boom"),
        _Response("ok", _usage(input_tokens=3, output_tokens=4)),
    ])
    with pytest.raises(ValueError):
        asyncio.run(llm_client.complete("p"))
    assert asyncio.run(llm_client.complete("p")) == "ok"
    u = llm_client.get_usage()
    assert u["calls"] == 1
    assert u["failed_attempts"] == 1
    assert u["input_tokens"] == 3 and u["output_tokens"] == 4


def test_get_usage_returns_copy():
    llm_client._record_call("anthropic", "m", input_tokens=5, output_tokens=1)
    snap = llm_client.get_usage()
    snap["input_tokens"] = 999
    assert llm_client.get_usage()["input_tokens"] == 5


# --------------------------------------------------------------------------
# Cloudflare / Ollama
# --------------------------------------------------------------------------

def test_cloudflare_usage_when_present_and_absent():
    llm_client._cf_record_usage(
        {"success": True, "result": {"response": "x",
                                     "usage": {"prompt_tokens": 12, "completion_tokens": 3,
                                               "total_tokens": 15}}},
        "@cf/test",
    )
    llm_client._cf_record_usage({"success": True, "result": {"response": "y"}}, "@cf/test")
    u = llm_client.get_usage()
    assert u["calls"] == 2
    assert u["input_tokens"] == 12 and u["output_tokens"] == 3
    assert u["calls_without_usage"] == 1
    assert u["provider"] == "cloudflare" and u["model"] == "@cf/test"


def test_ollama_usage_via_fake_litellm(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    responses = [
        types.SimpleNamespace(
            choices=[types.SimpleNamespace(message=types.SimpleNamespace(content="a"))],
            usage=types.SimpleNamespace(prompt_tokens=9, completion_tokens=2),
        ),
        types.SimpleNamespace(
            choices=[types.SimpleNamespace(message=types.SimpleNamespace(content="b"))],
        ),
    ]

    async def fake_acompletion(**kwargs):
        return responses.pop(0)

    fake_litellm = types.ModuleType("litellm")
    fake_litellm.acompletion = fake_acompletion
    monkeypatch.setitem(sys.modules, "litellm", fake_litellm)

    assert asyncio.run(llm_client.complete("p")) == "a"
    assert asyncio.run(llm_client.complete("p")) == "b"
    u = llm_client.get_usage()
    assert u["calls"] == 2
    assert u["input_tokens"] == 9 and u["output_tokens"] == 2
    assert u["calls_without_usage"] == 1
    assert u["provider"] == "ollama"


# --------------------------------------------------------------------------
# Summary line / atexit hook
# --------------------------------------------------------------------------

EXPECTED_LINE = (
    "LLM usage: provider=anthropic model=test-model calls=2 input_tokens=1500 "
    "output_tokens=300 cache_read_tokens=40 cache_write_tokens=60"
)


def _two_calls():
    llm_client._record_call("anthropic", "test-model", input_tokens=1000,
                            output_tokens=200, cache_creation_input_tokens=60)
    llm_client._record_call("anthropic", "test-model", input_tokens=500,
                            output_tokens=100, cache_read_input_tokens=40)


def test_summary_line_format(capsys):
    _two_calls()
    llm_client._print_usage_summary()
    out = capsys.readouterr().out
    assert out == EXPECTED_LINE + "\n"


def test_summary_line_includes_failed_attempts(capsys):
    _two_calls()
    llm_client._record_failed_attempt("anthropic", "test-model")
    llm_client._print_usage_summary()
    assert capsys.readouterr().out == EXPECTED_LINE + " failed_attempts=1\n"


def test_no_line_when_zero_calls(capsys):
    llm_client._print_usage_summary()
    assert capsys.readouterr().out == ""
    # Failed attempts alone (no successful call) print nothing either.
    llm_client._record_failed_attempt("anthropic", "test-model")
    llm_client._print_usage_summary()
    assert capsys.readouterr().out == ""


def test_usage_log_disabled(monkeypatch, capsys):
    monkeypatch.setenv("LLM_USAGE_LOG", "0")
    _two_calls()
    llm_client._print_usage_summary()
    assert capsys.readouterr().out == ""


def test_hook_never_raises(monkeypatch):
    _two_calls()

    def broken(*a, **k):
        raise RuntimeError("stdout gone")

    monkeypatch.setattr(llm_client, "format_usage_line", broken)
    llm_client._print_usage_summary()  # must not raise


def test_atexit_prints_once_in_subprocess():
    code = (
        "import llm_client\n"
        "llm_client._record_call('anthropic', 'test-model', input_tokens=1000,"
        " output_tokens=200, cache_creation_input_tokens=60)\n"
        "llm_client._record_call('anthropic', 'test-model', input_tokens=500,"
        " output_tokens=100, cache_read_input_tokens=40)\n"
        "llm_client._register_usage_hook()\n"  # second registration is a no-op
    )
    env = dict(os.environ, LLM_USAGE_LOG="1")
    proc = subprocess.run(
        [sys.executable, "-c", code], cwd=str(PIPELINE), env=env,
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    lines = [l for l in proc.stdout.splitlines() if "LLM usage:" in l]
    assert lines == [EXPECTED_LINE]


# --------------------------------------------------------------------------
# tools/sum_llm_usage.py
# --------------------------------------------------------------------------

def test_sum_tool_parses_and_sums(tmp_path, capsys):
    a = tmp_path / "pdf_outputs" / "Doc1"
    b = tmp_path / "pdf_outputs" / "Doc2"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    (a / "run.log").write_text(
        "RUN STARTED 2026-12-01\n"
        "[10:00:01 +5s | Doc1] " + EXPECTED_LINE + "\n"
        "[10:01:00 +1m 4s | Doc1] some other line\n"
        "[10:02:00 +2m 0s | Doc1] LLM usage: provider=cloudflare model=@cf/x calls=4 "
        "input_tokens=0 output_tokens=0 cache_read_tokens=0 cache_write_tokens=0 "
        "calls_without_usage=4\n"
    )
    (b / "run.log").write_text(
        "[11:00:00 | Doc2] LLM usage: provider=anthropic model=test-model calls=1 "
        "input_tokens=500 output_tokens=100 cache_read_tokens=0 cache_write_tokens=0 "
        "failed_attempts=2\n"
    )
    (tmp_path / "notes.txt").write_text(EXPECTED_LINE + "\n")  # not a run.log: ignored

    rec = sum_llm_usage.parse_line("[x] " + EXPECTED_LINE)
    assert rec == {"provider": "anthropic", "model": "test-model", "calls": 2,
                   "input_tokens": 1500, "output_tokens": 300,
                   "cache_read_tokens": 40, "cache_write_tokens": 60,
                   "failed_attempts": 0, "calls_without_usage": 0}
    assert sum_llm_usage.parse_line("no marker here") is None

    files = list(sum_llm_usage.iter_log_files([str(tmp_path)]))
    totals = sum_llm_usage.sum_usage(sum_llm_usage._read_lines(files))
    ant = totals[("anthropic", "test-model")]
    assert ant["lines"] == 2 and ant["calls"] == 3
    assert ant["input_tokens"] == 2000 and ant["output_tokens"] == 400
    assert ant["cache_read_tokens"] == 40 and ant["cache_write_tokens"] == 60
    assert ant["failed_attempts"] == 2
    cf = totals[("cloudflare", "@cf/x")]
    assert cf["calls"] == 4 and cf["calls_without_usage"] == 4

    assert sum_llm_usage.main([str(tmp_path), "--price-in", "1", "--price-out", "5"]) == 0
    out = capsys.readouterr().out
    assert "run.log files scanned: 2" in out
    # anthropic: 2000 * 1 + 400 * 5 = 4000 -> $0.0040
    assert "estimated cost (input+output only): $0.0040" in out
    assert "estimated total cost: $0.0040" in out
