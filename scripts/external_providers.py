"""Optional integrations for Groq, ContentStudio, and VEED.

All paid/credit-consuming routes are opt-in. Groq is used only when a key is
configured and ALLOW_GROQ_API is enabled. ContentStudio AI-video jobs require
an explicit per-run credit ceiling and are never selected by strict long-form.
VEED cleaning is optional and only replaces a narration file after its result
has been downloaded and validated.
"""
from __future__ import annotations

import logging
import mimetypes
import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import requests

LOGGER = logging.getLogger("astro_blog.external_providers")

GROQ_BASE_URL = "https://api.groq.com/openai/v1"
CONTENTSTUDIO_BASE_URL = "https://api.contentstudio.io/api/v1"
VEED_BASE_URL = "https://api.veed.io/v1"


def _env(name: str, default: str = "") -> str:
    return str(os.environ.get(name, default) or "").strip()


def _safe_error(exc: BaseException) -> str:
    detail = re.sub(r"(?i)(Bearer\s+)[^\s]+", r"\1[REDACTED]", str(exc or ""))
    detail = re.sub(r"(?i)(api[_ -]?key[=: ]+)[^\s,;]+", r"\1[REDACTED]", detail)
    return detail[:260]


def _chat_text(payload: dict[str, Any]) -> str:
    choices = payload.get("choices") or []
    choice = choices[0] if choices else {}
    message = (choice.get("message") or {}) if isinstance(choice, dict) else {}
    value = message.get("content", "")
    if isinstance(value, list):
        return "".join(
            str(part.get("text") or "")
            for part in value
            if isinstance(part, dict) and part.get("type") in ("text", None)
        ).strip()
    return str(value or "").strip()


_GROQ_USAGE = {
    "spent_usd": 0.0,
    "reserved_usd": 0.0,
    "calls": 0,
    "prompt_tokens": 0,
    "completion_tokens": 0,
}
_GROQ_USAGE_LOCK = threading.Lock()


def groq_usage_snapshot() -> dict[str, Any]:
    """Return non-secret per-process Groq spend and token totals."""
    with _GROQ_USAGE_LOCK:
        return dict(_GROQ_USAGE)


def _groq_prices() -> tuple[float, float]:
    """Groq USD per-million-token rates; configurable if the model pricing changes."""
    try:
        input_price = float(_env("GROQ_INPUT_PRICE_PER_MILLION_USD", "0.33"))
        output_price = float(_env("GROQ_OUTPUT_PRICE_PER_MILLION_USD", "0.71"))
    except ValueError as exc:
        raise ValueError("Groq token prices must be numeric USD-per-million-token values") from exc
    if input_price < 0 or output_price < 0:
        raise ValueError("Groq token prices cannot be negative")
    return input_price, output_price


def generate_with_groq(prompt: str, system: str = "", *, purpose: str = "long-form script") -> str:
    """Generate text with Groq under an explicit per-process USD spend ceiling.

    Groq is a paid API. The route is disabled unless ALLOW_GROQ_API=true, and
    each request must fit within GROQ_MAX_RUN_USD after a conservative estimate
    of input tokens and the configured maximum output tokens. Actual usage is
    reconciled from the response when available.
    """
    api_key = _env("GROQ_API_KEY")
    if not api_key or _env("ALLOW_GROQ_API", "false").lower() not in {"1", "true", "yes", "on"}:
        return ""
    try:
        budget_usd = float(_env("GROQ_MAX_RUN_USD", "0.25"))
    except ValueError:
        LOGGER.error("Groq is enabled but GROQ_MAX_RUN_USD is not numeric; refusing the paid request.")
        return ""
    if budget_usd <= 0:
        LOGGER.warning("Groq is enabled but GROQ_MAX_RUN_USD is zero; refusing the paid request.")
        return ""

    model = _env("GROQ_MODEL", "openai/gpt-oss-120b")
    try:
        max_tokens = int(_env("GROQ_MAX_OUTPUT_TOKENS", "12000"))
    except ValueError:
        max_tokens = 12000
    max_tokens = max(512, min(max_tokens, 32768))
    try:
        input_price, output_price = _groq_prices()
    except ValueError as exc:
        LOGGER.error("%s; refusing the paid Groq request.", exc)
        return ""

    prompt_chars = len(str(system or "")) + len(str(prompt or ""))
    # Three characters/token deliberately overestimates typical prose/JSON input.
    estimated_input_tokens = max(1, math.ceil(prompt_chars / 3.0))
    projected_usd = (
        estimated_input_tokens * input_price + max_tokens * output_price
    ) / 1_000_000
    with _GROQ_USAGE_LOCK:
        remaining = budget_usd - _GROQ_USAGE["spent_usd"] - _GROQ_USAGE["reserved_usd"]
        if projected_usd > remaining:
            LOGGER.warning(
                "Groq %s skipped: conservative request estimate $%.5f exceeds "
                "remaining per-run budget $%.5f (cap $%.5f).",
                purpose, projected_usd, max(0.0, remaining), budget_usd,
            )
            return ""
        _GROQ_USAGE["reserved_usd"] += projected_usd

    settled = False
    try:
        body = {
            "model": model,
            "messages": [
                {
                    "role": "system",
                    "content": str(system or "Use only the supplied evidence. Do not invent facts."),
                },
                {"role": "user", "content": str(prompt or "")},
            ],
            "max_completion_tokens": max_tokens,
        }
        response = requests.post(
            f"{GROQ_BASE_URL}/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            json=body,
            timeout=(10, max(45, min(int(_env("GROQ_REQUEST_TIMEOUT", "180")), 600))),
        )
        response.raise_for_status()
        payload = response.json()
        usage = payload.get("usage") or {}
        try:
            prompt_tokens = int(usage.get("prompt_tokens") or estimated_input_tokens)
            completion_tokens = int(usage.get("completion_tokens") or max_tokens)
        except (TypeError, ValueError):
            prompt_tokens, completion_tokens = estimated_input_tokens, max_tokens
        actual_usd = (
            max(0, prompt_tokens) * input_price
            + max(0, completion_tokens) * output_price
        ) / 1_000_000
        with _GROQ_USAGE_LOCK:
            _GROQ_USAGE["reserved_usd"] = max(0.0, _GROQ_USAGE["reserved_usd"] - projected_usd)
            _GROQ_USAGE["spent_usd"] += actual_usd
            _GROQ_USAGE["calls"] += 1
            _GROQ_USAGE["prompt_tokens"] += max(0, prompt_tokens)
            _GROQ_USAGE["completion_tokens"] += max(0, completion_tokens)
        settled = True

        choices = payload.get("choices") or []
        finish_reason = str((choices[0] or {}).get("finish_reason") or "").casefold() if choices else ""
        if finish_reason in {"length", "max_tokens"}:
            LOGGER.warning(
                "Groq %s output was truncated and discarded; estimated billed cost $%.5f.",
                purpose, actual_usd,
            )
            return ""
        output = _chat_text(payload)
        if not output:
            LOGGER.warning("Groq returned an empty completion for %s; estimated billed cost $%.5f.", purpose, actual_usd)
            return ""
        actual_model = str(payload.get("model") or model)
        total_tokens = usage.get("total_tokens")
        suffix = f"; total_tokens={total_tokens}" if total_tokens is not None else ""
        LOGGER.info(
            "Groq completed %s via %s%s; request cost estimated $%.5f; per-run spend $%.5f/$%.2f.",
            purpose, actual_model, suffix, actual_usd, groq_usage_snapshot()["spent_usd"], budget_usd,
        )
        return output
    except requests.RequestException as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        LOGGER.warning("Groq unavailable for %s (HTTP %s): %s", purpose, status or "network", _safe_error(exc))
        return ""
    except Exception as exc:
        LOGGER.warning("Groq generation failed for %s (%s): %s", purpose, type(exc).__name__, _safe_error(exc))
        return ""
    finally:
        if not settled:
            with _GROQ_USAGE_LOCK:
                _GROQ_USAGE["reserved_usd"] = max(0.0, _GROQ_USAGE["reserved_usd"] - projected_usd)


def groq_healthcheck() -> dict[str, Any]:
    """Verify the configured Groq key/model with a tiny live completion."""
    api_key = _env("GROQ_API_KEY")
    if not api_key:
        return {"configured": False, "ready": False, "reason": "GROQ_API_KEY is empty"}
    model = _env("GROQ_MODEL", "openai/gpt-oss-120b")
    try:
        response = requests.post(
            f"{GROQ_BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": model,
                "messages": [{"role": "user", "content": "Reply with exactly READY."}],
                "max_completion_tokens": 12,
            },
            timeout=(10, 45),
        )
        response.raise_for_status()
        payload = response.json()
        output = _chat_text(payload)
        # Some chat-completions models wrap READY in punctuation or a short
        # explanation. The preflight only proves that the authenticated route
        # can return text; the script-stage validator owns content quality.
        ready = bool(output.strip())
        return {
            "configured": True,
            "ready": ready,
            "model": model,
            "reason": "" if ready else "Groq returned an empty smoke-test completion",
        }
    except Exception as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        return {"configured": True, "ready": False, "model": model, "reason": f"HTTP {status or 'network'}: {_safe_error(exc)}"}



CONTENTSTUDIO_MCP_DEFAULT_URL = "https://mcp.contentstudio.io/mcp"


def _contentstudio_mcp_message(response) -> dict[str, Any]:
    """Decode JSON or Server-Sent Events returned by the MCP Streamable HTTP transport."""
    try:
        payload = response.json()
        if isinstance(payload, dict):
            return payload
    except Exception:
        pass
    raw = str(getattr(response, "text", "") or "")
    messages = []
    for event in re.split(r"\r?\n\r?\n", raw):
        data_lines = [
            line[5:].lstrip()
            for line in event.splitlines()
            if line.startswith("data:")
        ]
        if not data_lines:
            continue
        candidate = "\n".join(data_lines).strip()
        if not candidate or candidate == "[DONE]":
            continue
        try:
            decoded = json.loads(candidate)
        except (TypeError, ValueError):
            continue
        if isinstance(decoded, dict):
            messages.append(decoded)
    if messages:
        return messages[-1]
    raise RuntimeError("ContentStudio MCP returned neither a JSON-RPC response nor an SSE data event")


def _contentstudio_mcp_request(
    method: str,
    params: dict[str, Any] | None = None,
    *,
    request_id: int | None = 1,
    session_id: str = "",
) -> tuple[dict[str, Any], str]:
    """Send one JSON-RPC request to ContentStudio's documented Streamable HTTP MCP endpoint."""
    api_key = _env("CONTENTSTUDIO_API_KEY") or _env("CONTENTSTUDIO_MCP_API_KEY")
    if not api_key:
        raise RuntimeError("CONTENTSTUDIO_API_KEY is required for ContentStudio MCP")
    endpoint = _env("CONTENTSTUDIO_MCP_URL", CONTENTSTUDIO_MCP_DEFAULT_URL).strip()
    if not endpoint.startswith("https://"):
        raise RuntimeError("ContentStudio MCP URL must use HTTPS")
    headers = {
        "X-API-Key": api_key,
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "MCP-Protocol-Version": "2025-03-26",
    }
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    body: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
    if request_id is not None:
        body["id"] = request_id
    if params is not None:
        body["params"] = params
    response = requests.post(endpoint, headers=headers, json=body, timeout=(10, 75))
    response.raise_for_status()
    returned_session = str(response.headers.get("Mcp-Session-Id") or session_id)
    if response.status_code in {202, 204} or not str(getattr(response, "text", "") or "").strip():
        return {}, returned_session
    message = _contentstudio_mcp_message(response)
    error = message.get("error")
    if error:
        detail = str(error.get("message") or error.get("code") or "JSON-RPC request failed")
        raise RuntimeError("ContentStudio MCP " + method + " failed: " + detail[:240])
    return message, returned_session


def _contentstudio_mcp_tools() -> list[dict[str, Any]]:
    """Initialize an MCP session and discover text-generation tools instead of guessing endpoint names."""
    initialize = {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "astro-blog-longform", "version": "1.0.0"},
    }
    message, session_id = _contentstudio_mcp_request("initialize", initialize, request_id=1)
    if not isinstance(message.get("result"), dict):
        raise RuntimeError("ContentStudio MCP initialization returned no result")
    _contentstudio_mcp_request(
        "notifications/initialized", request_id=None, session_id=session_id
    )
    message, session_id = _contentstudio_mcp_request(
        "tools/list", {}, request_id=2, session_id=session_id
    )
    tools = ((message.get("result") or {}).get("tools") or [])
    if not isinstance(tools, list):
        raise RuntimeError("ContentStudio MCP tools/list returned an invalid tool catalogue")
    return [item for item in tools if isinstance(item, dict)]


def _contentstudio_text_tool(tools: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Select a genuine text-writing/chat tool; exclude posting, captions, media and image/video tools."""
    excluded = ("post", "schedule", "publish", "caption", "hashtag", "image", "video", "media", "analytics")
    candidates = []
    for tool in tools:
        name = str(tool.get("name") or "").strip()
        description = str(tool.get("description") or "").strip()
        haystack = (name + " " + description).casefold()
        if any(token in haystack for token in excluded):
            continue
        if not any(token in haystack for token in ("text", "write", "writer", "content", "chat", "generate", "article")):
            continue
        schema = tool.get("inputSchema") or {}
        properties = schema.get("properties") if isinstance(schema, dict) else None
        if not isinstance(properties, dict):
            continue
        has_prompt = "messages" in properties or any(
            key.casefold() in {
                "prompt", "user_prompt", "input", "message", "query", "instruction",
                "instructions", "request", "text", "content", "brief",
            }
            for key in properties
        )
        if not has_prompt:
            continue
        score = 0
        if any(token in name.casefold() for token in ("chat", "write", "generate", "content")):
            score += 10
        if any(token in haystack for token in ("long-form", "article", "write content", "generate text", "ai chat")):
            score += 5
        candidates.append((score, tool))
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1] if candidates else None


def _contentstudio_text_arguments(
    tool: dict[str, Any], prompt: str, system: str, max_words: int
) -> dict[str, Any] | None:
    """Map a script prompt to the discovered tool schema and reject unknown required inputs."""
    schema = tool.get("inputSchema") or {}
    properties = schema.get("properties") or {}
    required = schema.get("required") or []
    if not isinstance(properties, dict):
        return None
    arguments: dict[str, Any] = {}
    prompt_keys = {
        "prompt", "user_prompt", "input", "message", "query", "instruction",
        "instructions", "request", "text", "content", "brief",
    }
    system_keys = {"system", "system_prompt", "system_instruction", "context"}
    word_keys = {"max_words", "word_limit", "max_output_words", "target_words"}
    for key, spec in properties.items():
        normalized = str(key).casefold()
        field_type = spec.get("type") if isinstance(spec, dict) else None
        if normalized == "messages":
            arguments[key] = [
                {"role": "system", "content": str(system or "")},
                {"role": "user", "content": str(prompt or "")},
            ]
        elif normalized in prompt_keys and field_type in (None, "string"):
            arguments[key] = str(prompt or "")
        elif normalized in system_keys and field_type in (None, "string"):
            arguments[key] = str(system or "")
        elif normalized in word_keys and field_type in (None, "integer", "number"):
            arguments[key] = max_words
        elif normalized in {"workspace_id", "workspaceid"}:
            arguments[key] = _env("CONTENTSTUDIO_WORKSPACE_ID")
        elif normalized in {"model", "model_id"} and _env("CONTENTSTUDIO_AI_TEXT_MODEL"):
            arguments[key] = _env("CONTENTSTUDIO_AI_TEXT_MODEL")
        elif normalized in {"mode", "content_type", "type"}:
            enum = spec.get("enum") if isinstance(spec, dict) else None
            if isinstance(enum, list):
                choice = next((x for x in enum if str(x).casefold() in {"content", "text", "article", "chat"}), None)
                if choice is not None:
                    arguments[key] = choice
    if any(key not in arguments for key in required):
        return None
    return arguments


def _contentstudio_mcp_extract_text(result: dict[str, Any]) -> str:
    if result.get("isError"):
        raise RuntimeError("ContentStudio MCP text tool reported an error")
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        for key in ("script", "text", "output", "content", "response", "message", "result"):
            value = structured.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    blocks = result.get("content") or []
    texts = []
    if isinstance(blocks, list):
        for block in blocks:
            if isinstance(block, dict) and block.get("type") == "text":
                value = str(block.get("text") or "").strip()
                if value:
                    texts.append(value)
    return "\n".join(texts).strip()


def contentstudio_ai_text_healthcheck() -> dict[str, Any]:
    """Discover whether this ContentStudio workspace exposes an MCP text-writing tool."""
    enabled = _env("CONTENTSTUDIO_AI_TEXT_ENABLED", "false").strip().casefold() in {"1", "true", "yes", "on"}
    if not enabled:
        return {"configured": bool(_env("CONTENTSTUDIO_API_KEY")), "ready": False, "reason": "AI text route is not explicitly enabled"}
    if not (_env("CONTENTSTUDIO_API_KEY") or _env("CONTENTSTUDIO_MCP_API_KEY")):
        return {"configured": False, "ready": False, "reason": "ContentStudio API key is missing"}
    try:
        tools = _contentstudio_mcp_tools()
        selected = _contentstudio_text_tool(tools)
        return {
            "configured": True,
            "ready": bool(selected),
            "tool": str(selected.get("name")) if selected else "",
            "reason": "" if selected else "MCP catalogue exposes no supported text-writing tool",
        }
    except Exception as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        return {
            "configured": True,
            "ready": False,
            "reason": f"MCP discovery failed (HTTP {status or type(exc).__name__})",
        }


def generate_with_contentstudio_ai_text(
    prompt: str, system: str = "", *, purpose: str = "long-form script"
) -> str:
    """Use ContentStudio AI Studio only when its MCP catalogue exposes a real text-writing tool.

    The API does not assume a REST text-generation endpoint. It discovers supported
    tools from the documented MCP server at runtime and safely skips if none exists.
    """
    if _env("CONTENTSTUDIO_AI_TEXT_ENABLED", "false").strip().casefold() not in {"1", "true", "yes", "on"}:
        return ""
    try:
        max_words = int(_env("CONTENTSTUDIO_AI_TEXT_MAX_WORDS", "2200"))
    except (TypeError, ValueError):
        LOGGER.warning("ContentStudio AI text max-word limit is invalid; skipping the credit-metered route.")
        return ""
    if max_words <= 0:
        LOGGER.warning("ContentStudio AI text max-word limit must be positive; skipping the route.")
        return ""
    api_key = _env("CONTENTSTUDIO_API_KEY") or _env("CONTENTSTUDIO_MCP_API_KEY")
    if not api_key:
        return ""
    try:
        tools = _contentstudio_mcp_tools()
        tool = _contentstudio_text_tool(tools)
        if not tool:
            LOGGER.info("ContentStudio MCP exposes no text-writing tool; continuing to the next script provider.")
            return ""
        arguments = _contentstudio_text_arguments(tool, prompt, system, max_words)
        if arguments is None:
            LOGGER.info("ContentStudio MCP text tool requires unsupported inputs; continuing to the next provider.")
            return ""
        initialize = {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "astro-blog-longform", "version": "1.0.0"},
        }
        _, session_id = _contentstudio_mcp_request("initialize", initialize, request_id=11)
        _contentstudio_mcp_request(
            "notifications/initialized", request_id=None, session_id=session_id
        )
        message, session_id = _contentstudio_mcp_request(
            "tools/call",
            {"name": str(tool.get("name")), "arguments": arguments},
            request_id=12,
            session_id=session_id,
        )
        result = message.get("result") or {}
        output = _contentstudio_mcp_extract_text(result)
        if not output:
            LOGGER.warning("ContentStudio MCP text tool returned no usable text for %s.", purpose)
            return ""
        words = len(re.findall(r"\b[\w'-]+\b", output))
        if words > max_words:
            LOGGER.warning(
                "ContentStudio MCP output exceeded its %s-word ceiling (%s words); discarding it.",
                max_words, words,
            )
            return ""
        LOGGER.info(
            "ContentStudio AI text tool %s returned %s words for %s.",
            tool.get("name"), words, purpose,
        )
        return output
    except Exception as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        LOGGER.warning(
            "ContentStudio AI text generation unavailable (HTTP %s / %s); continuing to the next provider.",
            status or "provider", type(exc).__name__,
        )
        return ""

def _contentstudio_headers(api_key: str | None = None) -> dict[str, str]:
    key = api_key or _env("CONTENTSTUDIO_API_KEY")
    if not key:
        raise RuntimeError("CONTENTSTUDIO_API_KEY is not configured")
    return {"X-API-Key": key, "Accept": "application/json"}


def contentstudio_request(method: str, path: str, *, params=None, json_body=None, files=None, data=None, timeout=(10, 120)) -> dict[str, Any]:
    """Call a documented ContentStudio v1 endpoint without exposing the API key."""
    url = CONTENTSTUDIO_BASE_URL.rstrip("/") + "/" + str(path or "").lstrip("/")
    response = requests.request(
        method.upper(),
        url,
        headers=_contentstudio_headers(),
        params=params,
        json=json_body,
        files=files,
        data=data,
        timeout=timeout,
    )
    response.raise_for_status()
    payload = response.json()
    if isinstance(payload, dict) and payload.get("status") is False:
        raise RuntimeError(str(payload.get("message") or "ContentStudio returned status=false"))
    return payload


def contentstudio_healthcheck() -> dict[str, Any]:
    api_key = _env("CONTENTSTUDIO_API_KEY")
    if not api_key:
        return {"configured": False, "ready": False, "reason": "CONTENTSTUDIO_API_KEY is empty"}
    try:
        user = contentstudio_request("GET", "/me")
        workspace_id = _env("CONTENTSTUDIO_WORKSPACE_ID")
        workspaces = contentstudio_request("GET", "/workspaces") if not workspace_id else None
        if workspace_id:
            contentstudio_request("GET", f"/workspaces/{workspace_id}/accounts")
        return {
            "configured": True,
            "ready": True,
            "workspace_configured": bool(workspace_id),
            "workspace_count": len((workspaces or {}).get("data") or []) if workspaces else None,
            "user_id_present": bool((user.get("data") or {}).get("id") or user.get("id")),
        }
    except Exception as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        return {"configured": True, "ready": False, "reason": f"HTTP {status or 'network'}: {_safe_error(exc)}"}


def contentstudio_upload_media(path: str | Path) -> dict[str, Any]:
    """Upload one local audio/video file to the ContentStudio media library.

    ContentStudio returns a storage URL that can be consumed by VEED's public-URL
    job API. The asset remains in the configured ContentStudio workspace library.
    """
    workspace_id = _env("CONTENTSTUDIO_WORKSPACE_ID")
    if not workspace_id:
        raise RuntimeError("CONTENTSTUDIO_WORKSPACE_ID is required to upload media")
    source = Path(path)
    if not source.is_file() or source.stat().st_size == 0:
        raise RuntimeError(f"Media file is missing or empty: {source}")
    mime = mimetypes.guess_type(source.name)[0] or "application/octet-stream"
    with source.open("rb") as handle:
        payload = contentstudio_request(
            "POST",
            f"/workspaces/{workspace_id}/media",
            files={"file": (source.name, handle, mime)},
            timeout=(10, 300),
        )
    data_value = payload.get("data") or {}
    url = str(data_value.get("url") or "").strip()
    if not url.startswith(("https://", "http://")):
        raise RuntimeError("ContentStudio upload response did not include a public media URL")
    return {"media_id": data_value.get("_id") or data_value.get("id"), "url": url, "name": data_value.get("name") or source.name}


def veed_clean_audio_from_url(audio_url: str, output_path: str | Path) -> Path:
    """Run VEED Clean Audio on a public URL and download its completed audio result."""
    api_key = _env("VEED_API_KEY")
    if not api_key:
        raise RuntimeError("VEED_API_KEY is not configured")
    if not str(audio_url).startswith(("https://", "http://")):
        raise ValueError("VEED Clean Audio requires a public HTTP(S) media URL")
    headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}
    response = requests.post(
        f"{VEED_BASE_URL}/clean-audio",
        headers={**headers, "Content-Type": "application/json"},
        json={
            "audio_url": audio_url,
            "normalize_loudness": False,
            "output_format": "wav",
        },
        timeout=(10, 60),
    )
    response.raise_for_status()
    accepted = response.json()
    root_data = accepted.get("data") or accepted
    job_id = str(root_data.get("job_id") or "").strip()
    if not job_id:
        raise RuntimeError("VEED Clean Audio accepted no job_id")
    try:
        poll_seconds = max(3.0, min(float(_env("VEED_POLL_SECONDS", "10")), 30.0))
        timeout_seconds = max(60.0, min(float(_env("VEED_JOB_TIMEOUT_SECONDS", "1200")), 3600.0))
    except ValueError:
        poll_seconds, timeout_seconds = 10.0, 1200.0
    deadline = time.monotonic() + timeout_seconds
    result_data: dict[str, Any] = {}
    while time.monotonic() < deadline:
        time.sleep(poll_seconds)
        status_response = requests.get(
            f"{VEED_BASE_URL}/clean-audio/{job_id}",
            headers=headers,
            timeout=(10, 60),
        )
        status_response.raise_for_status()
        payload = status_response.json()
        result_data = payload.get("data") or payload
        status = str(result_data.get("status") or payload.get("status") or "").upper()
        if status in {"FAILED", "ERROR", "CANCELLED"}:
            raise RuntimeError(f"VEED Clean Audio job {job_id} ended with status {status}")
        if status == "COMPLETED":
            break
    else:
        raise TimeoutError(f"VEED Clean Audio job {job_id} exceeded {timeout_seconds:.0f}s")
    result = result_data.get("result") or {}
    audio = result_data.get("audio") or result.get("audio") or {}
    download_url = str(audio.get("url") or result_data.get("url") or result.get("url") or "").strip()
    if not download_url.startswith(("https://", "http://")):
        raise RuntimeError("VEED completed but returned no audio download URL")
    downloaded = requests.get(download_url, timeout=(10, 180))
    downloaded.raise_for_status()
    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(downloaded.content)
    if destination.stat().st_size < 1024:
        destination.unlink(missing_ok=True)
        raise RuntimeError("VEED returned an empty or invalid cleaned-audio file")
    return destination


def veed_reframe_from_url(
    video_url: str,
    output_path: str | Path,
    *,
    source_duration_seconds: float,
    captions: str = "none",
    accent_color: str | None = None,
) -> dict[str, Any]:
    """Reframe an existing landscape short to 9:16 through VEED's Reframe API.

    This is an opt-in short-form lane only. It never edits the 16:9 long-form
    master. Captions default to none so the pipeline can apply its own validated
    word-level caption track after reframing.
    """
    if _env("VEED_REFRAME_ENABLED", "false").lower() not in {"1", "true", "yes", "on"}:
        raise RuntimeError("VEED Reframe is disabled")
    api_key = _env("VEED_API_KEY")
    if not api_key:
        raise RuntimeError("VEED_API_KEY is not configured")
    if not str(video_url).startswith(("https://", "http://")):
        raise ValueError("VEED Reframe requires a public HTTP(S) video URL")
    duration = float(source_duration_seconds)
    if duration <= 0 or duration > 600:
        raise ValueError("VEED Reframe accepts source clips up to 600 seconds")
    if captions not in {"none", "clean", "boxed", "highlight", "pill"}:
        raise ValueError("Unsupported VEED Reframe caption style")
    try:
        max_usd = float(_env("VEED_REFRAME_MAX_USD", "0"))
    except ValueError as exc:
        raise ValueError("VEED_REFRAME_MAX_USD must be a valid dollar amount") from exc
    if max_usd <= 0:
        raise RuntimeError("Set a positive VEED_REFRAME_MAX_USD ceiling before using Reframe")
    billed_minutes = max(1, int((duration + 59.999) // 60))
    estimated_usd = billed_minutes * 0.50
    if estimated_usd > max_usd:
        raise RuntimeError(
            f"VEED Reframe estimate ${estimated_usd:.2f} exceeds configured ceiling ${max_usd:.2f}"
        )

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    request_body: dict[str, Any] = {
        "video_url": video_url,
        "captions": captions,
    }
    if accent_color and captions in {"highlight", "pill"}:
        if not re.fullmatch(r"#[0-9A-Fa-f]{6}", accent_color):
            raise ValueError("VEED Reframe accent_color must be #RRGGBB")
        request_body["accent_color"] = accent_color

    submitted = requests.post(
        f"{VEED_BASE_URL}/reframe",
        headers=headers,
        json=request_body,
        timeout=(10, 90),
    )
    submitted.raise_for_status()
    submit_data = submitted.json().get("data") or {}
    job_id = str(submit_data.get("job_id") or "").strip()
    if not job_id:
        raise RuntimeError("VEED Reframe returned no job_id")

    try:
        poll_seconds = max(3.0, min(float(_env("VEED_POLL_SECONDS", "10")), 30.0))
        timeout_seconds = max(60.0, min(float(_env("VEED_JOB_TIMEOUT_SECONDS", "1200")), 3600.0))
    except ValueError:
        poll_seconds, timeout_seconds = 10.0, 1200.0
    deadline = time.monotonic() + timeout_seconds
    result_data: dict[str, Any] = {}
    while time.monotonic() < deadline:
        time.sleep(poll_seconds)
        status_response = requests.get(
            f"{VEED_BASE_URL}/reframe/{job_id}",
            headers=headers,
            timeout=(10, 60),
        )
        status_response.raise_for_status()
        payload = status_response.json()
        result_data = payload.get("data") or {}
        status = str(result_data.get("status") or "").upper()
        if status in {"FAILED", "ERROR", "CANCELLED"}:
            error = result_data.get("error") or {}
            raise RuntimeError(
                f"VEED Reframe job {job_id} ended with {status}: "
                f"{str(error.get('message') or error.get('code') or '')[:180]}"
            )
        if status == "COMPLETED":
            break
    else:
        raise TimeoutError(f"VEED Reframe job {job_id} exceeded {timeout_seconds:.0f}s")

    result = result_data.get("result") or {}
    video = result.get("video") or {}
    download_url = str(video.get("url") or "").strip()
    if not download_url.startswith(("https://", "http://")):
        raise RuntimeError("VEED Reframe completed but returned no video URL")
    downloaded = requests.get(download_url, timeout=(10, 240))
    downloaded.raise_for_status()
    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(downloaded.content)
    if destination.stat().st_size < 10_000:
        destination.unlink(missing_ok=True)
        raise RuntimeError("VEED Reframe returned an empty or invalid MP4")

    ffprobe = shutil.which("ffprobe")
    if ffprobe:
        probe = subprocess.run(
            [
                ffprobe, "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=width,height", "-of", "json", str(destination),
            ],
            capture_output=True, text=True, timeout=60, check=True,
        )
        streams = json.loads(probe.stdout).get("streams") or []
        if not streams or int(streams[0].get("height", 0)) <= int(streams[0].get("width", 0)):
            destination.unlink(missing_ok=True)
            raise RuntimeError("VEED Reframe output failed 9:16 portrait validation")

    return {
        "job_id": job_id,
        "output_path": str(destination),
        "estimated_usd": estimated_usd,
        "credits_estimated": submit_data.get("credits_estimated"),
        "credits_charged": result_data.get("credits_charged"),
        "status": "COMPLETED",
        "duration_seconds": duration,
        "captions": captions,
    }


def reframe_short_with_veed(
    video_path: str | Path,
    output_path: str | Path,
    *,
    captions: str = "none",
) -> dict[str, Any] | None:
    """Upload a local short to ContentStudio, then run VEED's optional Reframe."""
    if _env("VEED_REFRAME_ENABLED", "false").lower() not in {"1", "true", "yes", "on"}:
        return None
    source = Path(video_path)
    if not source.is_file() or source.stat().st_size == 0:
        raise RuntimeError(f"Short-form source is missing or empty: {source}")
    # ffprobe is required to estimate cost before submitting the paid job.
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        raise RuntimeError("ffprobe is required to estimate VEED Reframe cost before submission")
    probe = subprocess.run(
        [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(source)],
        capture_output=True, text=True, timeout=60, check=True,
    )
    duration = float(probe.stdout.strip())
    if duration <= 0 or duration > 600:
        raise RuntimeError("VEED Reframe source must be between 0 and 600 seconds")
    uploaded = contentstudio_upload_media(source)
    return veed_reframe_from_url(
        uploaded["url"],
        output_path,
        source_duration_seconds=duration,
        captions=captions,
    )


def clean_audio_with_veed(audio_path: str | Path) -> Path | None:
    """Optionally clean narration, using ContentStudio as durable media ingress.

    Disabled by default. Strict long-form keeps the original Edge TTS narration
    unless VEED_CLEAN_AUDIO_ENABLED=true and both APIs are configured.
    """
    enabled = _env("VEED_CLEAN_AUDIO_ENABLED", "false").lower() in {"1", "true", "yes", "on"}
    if not enabled:
        return None
    if not _env("VEED_API_KEY") or not _env("CONTENTSTUDIO_API_KEY") or not _env("CONTENTSTUDIO_WORKSPACE_ID"):
        LOGGER.warning("VEED cleaning requested but VEED/ContentStudio credentials or workspace are missing; keeping original narration.")
        return None
    source = Path(audio_path)
    try:
        if not source.is_file() or source.stat().st_size == 0:
            raise RuntimeError("VEED source narration is missing or empty")
        if source.stat().st_size > 512 * 1024 * 1024:
            raise RuntimeError("VEED Clean Audio accepts at most 512 MB per audio file")
        ffprobe = shutil.which("ffprobe")
        if not ffprobe:
            raise RuntimeError("ffprobe is required to estimate VEED Clean Audio cost before submission")
        probe = subprocess.run(
            [
                ffprobe, "-v", "error", "-show_entries", "format=duration",
                "-of", "default=nw=1:nk=1", str(source),
            ],
            capture_output=True, text=True, timeout=60, check=True,
        )
        duration_seconds = float(probe.stdout.strip())
        if not 0 < duration_seconds <= 1800:
            raise RuntimeError("VEED Clean Audio source must be between 0 and 30 minutes")
        try:
            max_usd = float(_env("VEED_CLEAN_AUDIO_MAX_USD", "0"))
        except ValueError as exc:
            raise RuntimeError("VEED_CLEAN_AUDIO_MAX_USD must be a valid dollar amount") from exc
        if max_usd <= 0:
            raise RuntimeError("Set a positive VEED_CLEAN_AUDIO_MAX_USD ceiling before enabling audio cleanup")
        billed_minutes = max(1, int((int(duration_seconds + 0.999) + 59) // 60))
        estimated_usd = billed_minutes * 0.0125
        if estimated_usd > max_usd:
            raise RuntimeError(
                f"VEED Clean Audio estimate ${estimated_usd:.4f} exceeds configured ceiling ${max_usd:.4f}"
            )
        uploaded = contentstudio_upload_media(source)
        cleaned_path = source.with_name(f"{source.stem}_veed_cleaned.wav")
        output = veed_clean_audio_from_url(uploaded["url"], cleaned_path)
        LOGGER.info(
            "VEED cleaned narration downloaded successfully (ContentStudio media id %s); "
            "estimated audio-cleaning charge $%.4f.",
            uploaded.get("media_id") or "unknown",
            estimated_usd,
        )
        return output
    except Exception as exc:
        LOGGER.warning("VEED clean-audio stage failed; preserving original narrator audio (%s): %s", type(exc).__name__, _safe_error(exc))
        return None


def contentstudio_video_models() -> list[dict[str, Any]]:
    """Return the current workspace's published AI video models."""
    workspace_id = _env("CONTENTSTUDIO_WORKSPACE_ID")
    if not workspace_id:
        raise RuntimeError("CONTENTSTUDIO_WORKSPACE_ID is required")
    payload = contentstudio_request("GET", f"/workspaces/{workspace_id}/ai/videos/models")
    rows = payload.get("models") or (payload.get("data") or {}).get("models") or []
    return [row for row in rows if isinstance(row, dict)]


def contentstudio_generate_video(prompt: str, *, duration_seconds: int = 5, aspect_ratio: str = "16:9") -> dict[str, Any]:
    """Generate one optional synthetic clip for non-strict profiles only.

    The caller must set CONTENTSTUDIO_AI_VIDEO_ENABLED=true and a positive
    CONTENTSTUDIO_AI_VIDEO_MAX_CREDITS ceiling. Strict long-form never calls this.
    """
    if _env("CONTENTSTUDIO_AI_VIDEO_ENABLED", "false").lower() not in {"1", "true", "yes", "on"}:
        raise RuntimeError("ContentStudio AI video generation is disabled")
    workspace_id = _env("CONTENTSTUDIO_WORKSPACE_ID")
    if not workspace_id:
        raise RuntimeError("CONTENTSTUDIO_WORKSPACE_ID is required")
    model = _env("CONTENTSTUDIO_VIDEO_MODEL")
    if not model:
        models = contentstudio_video_models()
        model = next(
            (
                str(row.get("key") or "")
                for row in models
                if "text-to-video" in (row.get("modes") or [])
            ),
            "",
        )
    if not model:
        raise RuntimeError("ContentStudio workspace has no model with text-to-video support")
    try:
        budget = int(_env("CONTENTSTUDIO_AI_VIDEO_MAX_CREDITS", "0"))
        duration = max(2, min(int(duration_seconds), 15))
    except ValueError as exc:
        raise ValueError("ContentStudio video duration/budget settings must be integers") from exc
    if budget <= 0:
        raise RuntimeError("Set CONTENTSTUDIO_AI_VIDEO_MAX_CREDITS to a positive per-job ceiling before generating")
    estimate = contentstudio_request(
        "POST",
        f"/workspaces/{workspace_id}/ai/videos/estimate",
        json_body={
            "duration_seconds": duration,
            "model": model,
            "resolution": _env("CONTENTSTUDIO_VIDEO_RESOLUTION", "720p"),
            "generation_mode": "text-to-video",
            "enable_audio": False,
            "aspect_ratio": aspect_ratio,
            "enhance_prompt": True,
        },
    )
    estimate_data = estimate.get("data") or estimate
    estimate_value = estimate_data.get("estimated_credits")
    if estimate_value is None:
        estimate_value = estimate_data.get("credits")
    if estimate_value is None:
        raise RuntimeError("ContentStudio estimate returned no credit amount; refusing paid video generation")
    try:
        estimated_credits = int(estimate_value)
    except (TypeError, ValueError) as exc:
        raise RuntimeError("ContentStudio estimate returned an invalid credit amount") from exc
    if estimated_credits < 0:
        raise RuntimeError("ContentStudio estimate returned a negative credit amount")
    if estimated_credits > budget:
        raise RuntimeError(f"ContentStudio estimate {estimated_credits} credits exceeds configured ceiling {budget}")
    submission = contentstudio_request(
        "POST",
        f"/workspaces/{workspace_id}/ai/videos/generate",
        json_body={
            "prompt": str(prompt)[:3000],
            "model": model,
            "duration_seconds": duration,
            "resolution": _env("CONTENTSTUDIO_VIDEO_RESOLUTION", "720p"),
            "aspect_ratio": aspect_ratio,
            "enable_audio": False,
            "enhance_prompt": True,
            "use_brand": False,
        },
        timeout=(10, 120),
    )
    data_value = submission.get("data") or submission
    job_id = str(data_value.get("job_id") or "").strip()
    if not job_id:
        raise RuntimeError("ContentStudio accepted no AI video job_id")
    return {
        "job_id": job_id,
        "model": model,
        "estimated_credits": estimated_credits,
        "status": data_value.get("status") or "queued",
        "status_path": f"/workspaces/{workspace_id}/ai/jobs/{job_id}",
    }


def contentstudio_get_video_job(job_id: str) -> dict[str, Any]:
    workspace_id = _env("CONTENTSTUDIO_WORKSPACE_ID")
    if not workspace_id:
        raise RuntimeError("CONTENTSTUDIO_WORKSPACE_ID is required")
    return contentstudio_request("GET", f"/workspaces/{workspace_id}/ai/jobs/{job_id}")


def contentstudio_create_draft(channel: str, package: dict[str, Any], video_url: str) -> dict[str, Any] | None:
    """Create a non-publishing ContentStudio draft for an already-verified YouTube video."""
    if _env("CONTENTSTUDIO_DRAFTS_ENABLED", "false").lower() not in {"1", "true", "yes", "on"}:
        return None
    if not _env("CONTENTSTUDIO_API_KEY") or not _env("CONTENTSTUDIO_WORKSPACE_ID"):
        LOGGER.info("ContentStudio drafts enabled but API key/workspace is not configured; skipping.")
        return None
    suffix = "ASTRO_TOBBY" if str(channel).casefold() in {"astrotobby", "astro_tobby"} else "DIJITOL_NOMAD"
    account_ids = [
        value.strip()
        for value in _env(f"CONTENTSTUDIO_ACCOUNT_IDS_{suffix}").split(",")
        if value.strip()
    ]
    if not account_ids:
        LOGGER.info("ContentStudio draft skipped: no account IDs configured for %s.", channel)
        return None
    text = " ".join(
        part for part in (
            str(package.get("title") or "").strip(),
            str(package.get("description") or "").strip(),
            str(video_url or "").strip(),
        ) if part
    )
    payload = contentstudio_request(
        "POST",
        f"/workspaces/{_env('CONTENTSTUDIO_WORKSPACE_ID')}/posts",
        json_body={
            "content": {"text": text},
            "accounts": account_ids,
            "scheduling": {"publish_type": "draft"},
        },
        timeout=(10, 90),
    )
    data_value = payload.get("data") or payload
    return {
        "post_id": data_value.get("id") or data_value.get("_id"),
        "status": "draft",
        "accounts": account_ids,
    }


def main() -> int:
    import argparse
    import json

    parser = argparse.ArgumentParser(description="Check optional Groq, ContentStudio and VEED integrations.")
    parser.add_argument("--check-groq", action="store_true")
    parser.add_argument("--check-contentstudio", action="store_true")
    args = parser.parse_args()
    if args.check_groq:
        print(json.dumps(groq_healthcheck(), indent=2))
    if args.check_contentstudio:
        print(json.dumps(contentstudio_healthcheck(), indent=2))
    if not args.check_groq and not args.check_contentstudio:
        parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
