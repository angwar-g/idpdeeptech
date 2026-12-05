"""LLM client abstraction.

Same interface for Ollama (local laptop dev), Cloudflare Workers AI (remote)
and Anthropic's Claude API (remote). Provider chosen via env vars so no code
changes are needed when moving between environments.

Cloudflare calls go directly to the REST API instead of through litellm
because litellm's Cloudflare adapter has bugs around response-shape handling
(specifically: it crashes on tiktoken.encode(None) when the model returns
content as null, which happens with larger prompts and certain newer models).
We do still use litellm for Ollama. Anthropic calls use the official
`anthropic` Python SDK (imported lazily, so it is only needed when
LLM_PROVIDER=anthropic).

Environment variables:
    LLM_PROVIDER         "ollama" (default), "cloudflare" or "anthropic"
    LLM_MODEL            Override the default model for the chosen provider.
                         For ollama: anything Ollama serves (default: "mistral").
                         For cloudflare: a Workers AI model slug like
                         "@cf/meta/llama-3.1-8b-instruct" (default).
                         For anthropic: a Claude model ID (default:
                         "claude-haiku-5-5").
    LLM_TEMPERATURE      Float, default 0 (deterministic). Ignored for
                         anthropic: current Claude models reject non-default
                         sampling parameters with HTTP 400.

Cloudflare-only:
    CLOUDFLARE_ACCOUNT_ID   Your account ID, found in the dashboard URL.
    CLOUDFLARE_API_TOKEN    A Workers AI token (Profile > API Tokens, with
                            "Workers AI Read" permission).

Ollama-only:
    OLLAMA_BASE_URL      Defaults to http://localhost:11434.

Anthropic-only:
    ANTHROPIC_API_KEY    Claude API key; read by the SDK itself (never passed
                         through this module).
    LLM_EFFORT           Optional: "low", "medium", "high", "xhigh" or "max".
                         Sent as output_config.effort; omitted when unset, in
                         which case the model's default effort applies.
    LLM_MAX_TOKENS       Optional integer; replaces the computed max_tokens
                         (see below). The SDK refuses non-streaming requests
                         above roughly 21000 tokens.
    LLM_MAX_RETRIES      Optional integer, default 4. The SDK retries 429,
                         5xx and connection errors with backoff.

    max_tokens for anthropic: thinking tokens count against max_tokens, so the
    callers' caps (e.g. 1500, tuned for the Cloudflare models) could cut the
    JSON off. The caller's value is therefore treated as a floor of 16000:
    max(max_tokens or 0, 16000), unless LLM_MAX_TOKENS is set.

Usage:
    from llm_client import complete
    text = await complete(prompt, max_tokens=1500)
"""

from __future__ import annotations

import asyncio
import json
import os

# Load .env BEFORE any imports that might read env vars at import time.
# python-dotenv walks upward from the cwd to find .env, so this works
# regardless of which directory the subprocess was launched in.
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

import aiohttp


def _provider() -> str:
    return os.environ.get("LLM_PROVIDER", "ollama").lower().strip()


def _model_for(provider: str) -> str:
    override = os.environ.get("LLM_MODEL", "").strip()
    if override:
        return override
    if provider == "cloudflare":
        return "@cf/meta/llama-3.1-8b-instruct"
    if provider == "anthropic":
        return "claude-haiku-5-5"
    return "mistral"


def _temperature() -> float:
    raw = os.environ.get("LLM_TEMPERATURE", "0").strip()
    try:
        return float(raw)
    except ValueError:
        return 0.0


async def _complete_cloudflare(prompt: str, model: str, max_tokens: int | None) -> str:
    """Call Cloudflare Workers AI directly. Bypasses litellm.

    Cloudflare's REST shape is:
        POST https://api.cloudflare.com/client/v4/accounts/{id}/ai/run/{model}
        Body: { "messages": [...], "max_tokens": N }
        Response: { "result": { "response": "..." }, "success": true, ... }
        Errors:   { "errors": [{"code": N, "message": "..."}], "success": false }
    """
    account_id = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
    api_token = (
        os.environ.get("CLOUDFLARE_API_TOKEN", "").strip()
        or os.environ.get("CLOUDFLARE_API_KEY", "").strip()
    )
    if not account_id or not api_token:
        raise RuntimeError(
            "LLM_PROVIDER=cloudflare requires CLOUDFLARE_ACCOUNT_ID and "
            "CLOUDFLARE_API_TOKEN (or CLOUDFLARE_API_KEY) in the environment."
        )

    url = (
        f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/{model}"
    )
    headers = {
        "Authorization": f"Bearer {api_token}",
        "Content-Type": "application/json",
    }
    body: dict = {"messages": [{"role": "user", "content": prompt}]}
    if max_tokens is not None:
        body["max_tokens"] = max_tokens

    async with aiohttp.ClientSession() as session:
        async with session.post(url, headers=headers, json=body) as resp:
            raw = await resp.text()
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                raise RuntimeError(
                    f"Cloudflare returned non-JSON (HTTP {resp.status}): {raw[:300]}"
                )

            if not data.get("success", False):
                errors = data.get("errors", [])
                msg = "; ".join(
                    f"[{e.get('code', '?')}] {e.get('message', '')}" for e in errors
                ) or raw[:300]
                raise RuntimeError(f"Cloudflare API error: {msg}")

            result = data.get("result", {}) or {}
            # Workers AI text models put the response in result.response.
            # Caveat: some newer models (e.g. Llama 3.3 70B) auto-parse the
            # output when it looks like JSON and return result.response as a
            # list/dict instead of a string. Older models always return a
            # string. Downstream code expects a string, so we coerce here:
            # if Cloudflare already parsed it for us, re-serialize back to
            # JSON text so feed_pdf.py / interactions_pdf.py can json.loads()
            # it normally.
            response = result.get("response", "")
            if response is None:
                return ""
            if isinstance(response, (list, dict)):
                return json.dumps(response, ensure_ascii=False)
            return str(response)


async def _complete_ollama(prompt: str, model: str, max_tokens: int | None, temperature: float) -> str:
    """Call Ollama via litellm (which works fine for Ollama)."""
    from litellm import acompletion

    kwargs: dict = {
        "model": f"ollama/{model}",
        "messages": [{"role": "user", "content": prompt}],
        "api_base": os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434"),
        "temperature": temperature,
    }
    if max_tokens is not None:
        kwargs["num_predict"] = max_tokens

    response = await acompletion(**kwargs)
    return response.choices[0].message.content  # type: ignore


_ANTHROPIC_EFFORTS = ("low", "medium", "high", "xhigh", "max")
_ANTHROPIC_MIN_MAX_TOKENS = 16000

# One AsyncAnthropic client per event loop. Each pipeline script runs a single
# asyncio.run(), so in practice this is one client per process; keying on the
# loop keeps it safe if a caller ever runs a second loop (the underlying HTTP
# connection pool is bound to the loop it was created on).
_anthropic_client = None
_anthropic_client_loop = None


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise RuntimeError(f"{name} must be an integer, got {raw!r}.")
    if value < 0:
        raise RuntimeError(f"{name} must not be negative, got {value}.")
    return value


def _get_anthropic_client():
    global _anthropic_client, _anthropic_client_loop
    from anthropic import AsyncAnthropic

    loop = asyncio.get_running_loop()
    if _anthropic_client is None or _anthropic_client_loop is not loop:
        # Zero-arg credentials: the SDK reads ANTHROPIC_API_KEY (loaded from
        # .env by load_dotenv above) itself.
        _anthropic_client = AsyncAnthropic(
            max_retries=_int_env("LLM_MAX_RETRIES", 4),
        )
        _anthropic_client_loop = loop
    return _anthropic_client


async def _complete_anthropic(prompt: str, model: str, max_tokens: int | None) -> str:
    """Call the Claude API via the official SDK (AsyncAnthropic).

    - No temperature/top_p/top_k and no `thinking` param: current models
      reject non-default sampling values, and adaptive thinking is on by
      default.
    - max_tokens: thinking tokens count against it, so the caller's value is
      raised to at least 16000 (LLM_MAX_TOKENS overrides this entirely).
    - Effort is sent as output_config.effort only when LLM_EFFORT is set.
    - Returns the concatenated text blocks (thinking blocks are skipped).
      On stop_reason "refusal" raises RuntimeError; on "max_tokens" prints a
      warning and returns the (possibly truncated) text so json_repair can
      try to salvage it.
    """
    try:
        import anthropic
    except ImportError:
        raise RuntimeError(
            "LLM_PROVIDER=anthropic requires the `anthropic` package "
            "(pip install anthropic)."
        )

    effort = os.environ.get("LLM_EFFORT", "").strip().lower()
    if effort and effort not in _ANTHROPIC_EFFORTS:
        raise RuntimeError(
            f"Invalid LLM_EFFORT={effort!r}. Expected one of: "
            + ", ".join(_ANTHROPIC_EFFORTS) + "."
        )

    if os.environ.get("LLM_MAX_TOKENS", "").strip():
        effective_max_tokens = _int_env("LLM_MAX_TOKENS", _ANTHROPIC_MIN_MAX_TOKENS)
    else:
        effective_max_tokens = max(max_tokens or 0, _ANTHROPIC_MIN_MAX_TOKENS)

    kwargs: dict = {
        "model": model,
        "max_tokens": effective_max_tokens,
        "messages": [{"role": "user", "content": prompt}],
    }
    if effort:
        kwargs["output_config"] = {"effort": effort}

    client = _get_anthropic_client()
    try:
        response = await client.messages.create(**kwargs)
    except anthropic.AuthenticationError as e:
        raise RuntimeError(
            f"Anthropic authentication failed (HTTP {e.status_code}): "
            "check ANTHROPIC_API_KEY."
        ) from e
    except anthropic.PermissionDeniedError as e:
        raise RuntimeError(
            f"Anthropic permission denied (HTTP {e.status_code}) for model "
            f"{model!r}: {e.message}"
        ) from e
    except anthropic.NotFoundError as e:
        raise RuntimeError(
            f"Anthropic not found (HTTP {e.status_code}); is LLM_MODEL={model!r} "
            f"a valid model ID? {e.message}"
        ) from e
    except anthropic.RateLimitError as e:
        raise RuntimeError(
            f"Anthropic rate limit (HTTP {e.status_code}) still hit after "
            "retries; lower --workers or raise LLM_MAX_RETRIES."
        ) from e
    except anthropic.BadRequestError as e:
        raise RuntimeError(
            f"Anthropic rejected the request (HTTP {e.status_code}): {e.message}"
        ) from e
    except anthropic.APIStatusError as e:
        raise RuntimeError(
            f"Anthropic API error (HTTP {e.status_code}): {e.message}"
        ) from e
    except anthropic.APIConnectionError as e:
        raise RuntimeError(
            f"Could not reach the Anthropic API ({type(e).__name__}) after retries."
        ) from e

    if response.stop_reason == "refusal":
        details = getattr(response, "stop_details", None)
        category = getattr(details, "category", None) if details else None
        raise RuntimeError(
            f"Anthropic model {model!r} refused the request"
            + (f" (category: {category})" if category else "") + "."
        )

    text = "".join(
        block.text for block in response.content if block.type == "text"
    )

    if response.stop_reason == "max_tokens":
        print(
            f"WARNING: Anthropic response hit max_tokens={effective_max_tokens}; "
            "output may be truncated."
        )

    return text


async def complete(prompt: str, max_tokens: int | None = None) -> str:
    """Send `prompt` to the configured LLM, return the response text.

    max_tokens caps the response length; pass None for the provider default.
    For LLM_PROVIDER=anthropic it is a floor instead: the request uses
    max(max_tokens or 0, 16000) (or LLM_MAX_TOKENS if set), because thinking
    tokens count against the cap.
    """
    provider = _provider()
    model_name = _model_for(provider)
    temperature = _temperature()

    if provider == "cloudflare":
        return await _complete_cloudflare(prompt, model_name, max_tokens)
    elif provider == "ollama":
        return await _complete_ollama(prompt, model_name, max_tokens, temperature)
    elif provider == "anthropic":
        return await _complete_anthropic(prompt, model_name, max_tokens)
    else:
        raise RuntimeError(
            f"Unknown LLM_PROVIDER={provider!r}. Expected 'ollama', "
            "'cloudflare' or 'anthropic'."
        )