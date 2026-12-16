"""OpenAI-compatible cloud LLM client with .env loading, BattleTag/key redaction, CostGuard, and preemption."""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable, Iterable

import httpx

from .cost_guard import CostGuard


REPO_ROOT = Path(__file__).resolve().parents[1]

DEFAULT_LLM_MODEL = "gpt-4.1-mini"
DEFAULT_OFFLINE_LLM_MODEL = "gpt-6.2-sol"

# Reference USD pricing per 1M tokens: (input_usd_per_1m, output_usd_per_1m).
# Environment variables HEARTHPILOT_LLM_INPUT_USD_PER_1M / HEARTHPILOT_LLM_OUTPUT_USD_PER_1M always take precedence.
MODEL_PRICING_USD_PER_1M: dict[str, tuple[float, float]] = {
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4.1": (2.00, 8.00),
    "gpt-6.2-sol": (2.50, 10.00),
}


def resolve_live_llm_model(model: str | None = None) -> str:
    """Resolve the low-latency live combat LLM model name."""
    if model is not None and model.strip():
        return model.strip()
    env_val = os.environ.get("HEARTHPILOT_LLM_MODEL", "").strip()
    return env_val or DEFAULT_LLM_MODEL


def resolve_offline_llm_model(model: str | None = None) -> str:
    """Resolve the deep-thinking offline compiler model, falling back to HEARTHPILOT_LLM_MODEL."""
    if model is not None and model.strip():
        return model.strip()
    offline_val = os.environ.get("HEARTHPILOT_OFFLINE_LLM_MODEL", "").strip()
    if offline_val:
        return offline_val
    live_val = os.environ.get("HEARTHPILOT_LLM_MODEL", "").strip()
    if live_val:
        return live_val
    return DEFAULT_OFFLINE_LLM_MODEL


def resolve_model_pricing(model: str | None) -> tuple[float, float] | None:
    """Look up reference (input_usd_per_1m, output_usd_per_1m) for known models."""
    raw = (model or "").strip().lower()
    if not raw:
        return None
    candidates = [raw]
    if "/" in raw:
        candidates.append(raw.rsplit("/", 1)[-1])
    for cand in candidates:
        if cand in MODEL_PRICING_USD_PER_1M:
            return MODEL_PRICING_USD_PER_1M[cand]
    for cand in candidates:
        for key in sorted(MODEL_PRICING_USD_PER_1M, key=len, reverse=True):
            if cand.startswith(key + "-") or cand.startswith(key + ":"):
                return MODEL_PRICING_USD_PER_1M[key]
    return None

_RE_BATTLETAG = re.compile(r"(?<![\w.-])([\w.-]{2,32}#\d{4,8})(?!\d)")
_RE_BEARER = re.compile(r"(Bearer\s+)[^\s\"']+", re.IGNORECASE)
_RE_SK_KEY = re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b")
_RE_FENCED_JSON = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)


class LLMClientError(RuntimeError):
    """Raised on HTTP, timeout, configuration, or response parsing failures."""


class LLMCancelledError(LLMClientError):
    """Raised when an in-flight or pending request is cancelled by cancel_event."""

    def __init__(self, message: str, *, dispatched: bool = False) -> None:
        super().__init__(message)
        self.dispatched = dispatched


class CostGuardTrippedError(LLMClientError):
    """Raised when CostGuard refuses a call due to budget, error streak, or ROI tripping."""


def load_dotenv(env_path: str | Path | None = None, *, override: bool = False) -> dict[str, str]:
    """Load key=value pairs from .env without external dependencies."""
    path = Path(env_path) if env_path is not None else (REPO_ROOT / ".env")
    loaded: dict[str, str] = {}
    if not path.is_file():
        return loaded
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, raw_val = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        val = raw_val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
            val = val[1:-1]
        elif "#" in val:
            val = val.split("#", 1)[0].strip()
        loaded[key] = val
        if override or not os.environ.get(key):
            os.environ[key] = val
    return loaded


def redact_secrets(text: str, secrets: Iterable[str] = ()) -> str:
    """Scrub API keys and Authorization Bearer tokens from text and error messages."""
    if not text:
        return ""
    out = _RE_BEARER.sub(r"\1[REDACTED]", text)
    out = _RE_SK_KEY.sub("[REDACTED]", out)
    for secret in secrets:
        if secret and len(secret) >= 4:
            out = out.replace(secret, "[REDACTED]")
    return out


def sanitize_player_names(
    text: str,
    own_names: Iterable[str] = (),
    opp_names: Iterable[str] = (),
) -> str:
    """Replace player nicknames and BattleTags with You / Opponent / Player before sending prompts."""
    if not text:
        return ""
    own_set = {n.strip() for n in own_names if n and n.strip()}
    opp_set = {n.strip() for n in opp_names if n and n.strip()}

    def _replace_btag(match: re.Match[str]) -> str:
        tag = match.group(1)
        prefix = tag.split("#", 1)[0]
        if tag in own_set or prefix in own_set:
            return "You"
        if tag in opp_set or prefix in opp_set:
            return "Opponent"
        return "Player"

    out = _RE_BATTLETAG.sub(_replace_btag, text)
    for name in sorted(own_set, key=len, reverse=True):
        out = out.replace(name, "You")
    for name in sorted(opp_set, key=len, reverse=True):
        out = out.replace(name, "Opponent")
    return out


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """Parse JSON from raw LLM output, tolerating markdown code fences and surrounding prose."""
    if not raw_text or not raw_text.strip():
        raise ValueError("Empty LLM response")
    text = raw_text.strip()

    candidates: list[str] = [text]
    for match in _RE_FENCED_JSON.finditer(text):
        fenced = match.group(1).strip()
        if fenced:
            candidates.insert(0, fenced)

    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass

    # Fallback: scan balanced top-level {...} object while respecting string literals.
    start = text.find("{")
    while start != -1:
        depth = 0
        in_string = False
        escape = False
        for idx in range(start, len(text)):
            ch = text[idx]
            if in_string:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_string = False
                continue
            if ch == '"':
                in_string = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    snippet = text[start : idx + 1]
                    try:
                        parsed = json.loads(snippet)
                        if isinstance(parsed, dict):
                            return parsed
                    except ValueError:
                        break
        start = text.find("{", start + 1)

    raise ValueError("No valid JSON object found in LLM response")


def _estimate_tokens(messages: list[dict[str, Any]]) -> int:
    chars = sum(len(str(m.get("content", ""))) + len(str(m.get("role", ""))) for m in messages)
    return max(1, math.ceil(chars / 3.0))


def estimate_chat_tokens(messages: list[dict[str, Any]], max_tokens: int = 512) -> tuple[int, int]:
    """Estimate (input_tokens, output_tokens) consistently across bridge pre-check and client."""
    return _estimate_tokens(messages), min(max(0, int(max_tokens)), 256)


def _safe_token_int(val: Any, default: int) -> int:
    if val is None or isinstance(val, bool):
        return default
    try:
        parsed = int(val)
    except (ValueError, TypeError, OverflowError):
        return default
    return max(0, parsed)


@dataclass
class LLMResponse:
    """Structured response returned by WildLLMClient."""

    content: str
    parsed: dict[str, Any] | None
    model: str
    input_tokens: int
    output_tokens: int
    elapsed_sec: float


class WildLLMClient:
    """OpenAI-compatible /chat/completions client with CostGuard, redaction, and cancel_event."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        offline: bool = False,
        timeout_sec: float | None = None,
        cost_guard: CostGuard | None = None,
        env_path: str | Path | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        load_dotenv(env_path)

        self.base_url = (base_url if base_url is not None else os.environ.get("HEARTHPILOT_LLM_BASE_URL", "")).strip().rstrip("/")
        self.api_key = (api_key if api_key is not None else os.environ.get("HEARTHPILOT_LLM_API_KEY", "")).strip()
        self.model = resolve_offline_llm_model(model) if offline else resolve_live_llm_model(model)

        if timeout_sec is not None:
            self.timeout_sec = float(timeout_sec)
        else:
            raw_t = os.environ.get("HEARTHPILOT_LLM_TIMEOUT_SEC", "4.5").strip()
            try:
                self.timeout_sec = float(raw_t)
            except ValueError:
                self.timeout_sec = 4.5

        self.cost_guard = cost_guard if cost_guard is not None else CostGuard.from_env(model=self.model)
        self._transport = transport

    def is_configured(self) -> bool:
        return bool(self.base_url and self.api_key and self.model and not self.api_key.startswith("sk-your-"))

    def _sanitize_messages(
        self,
        messages: list[dict[str, Any]],
        *,
        own_names: Iterable[str] = (),
        opp_names: Iterable[str] = (),
    ) -> list[dict[str, Any]]:
        sanitized: list[dict[str, Any]] = []
        for msg in messages:
            copy_msg = dict(msg)
            content = copy_msg.get("content")
            if isinstance(content, str):
                content = sanitize_player_names(content, own_names=own_names, opp_names=opp_names)
                content = redact_secrets(content, [self.api_key])
                copy_msg["content"] = content
            sanitized.append(copy_msg)
        return sanitized

    def _post_with_cancel(
        self,
        url: str,
        payload: dict[str, Any],
        headers: dict[str, str],
        timeout_sec: float,
        cancel_event: threading.Event | None,
    ) -> httpx.Response:
        if cancel_event is not None and cancel_event.is_set():
            raise LLMCancelledError("LLM request cancelled before dispatch", dispatched=False)

        client_kwargs: dict[str, Any] = {"timeout": httpx.Timeout(timeout_sec)}
        if self._transport is not None:
            client_kwargs["transport"] = self._transport
        else:
            # Independent short-lived connection per call so no shared pool state crosses threads.
            client_kwargs["limits"] = httpx.Limits(max_keepalive_connections=0)

        if cancel_event is None:
            with httpx.Client(**client_kwargs) as client:
                return client.post(url, json=payload, headers=headers)

        result_box: dict[str, Any] = {}
        done_event = threading.Event()

        def _worker() -> None:
            try:
                with httpx.Client(**client_kwargs) as client:
                    result_box["response"] = client.post(url, json=payload, headers=headers)
            except BaseException as exc:
                result_box["error"] = exc
            finally:
                done_event.set()

        thread = threading.Thread(target=_worker, daemon=True)
        thread.start()
        while not done_event.wait(0.02):
            if cancel_event.is_set():
                raise LLMCancelledError("LLM request cancelled by preemption", dispatched=True)
        if cancel_event.is_set():
            raise LLMCancelledError("LLM request cancelled by preemption", dispatched=True)
        if "error" in result_box:
            raise result_box["error"]
        return result_box["response"]

    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        expect_json: bool = False,
        temperature: float = 0.1,
        max_tokens: int = 512,
        timeout_sec: float | None = None,
        cancel_event: threading.Event | None = None,
        own_names: Iterable[str] = (),
        opp_names: Iterable[str] = (),
        track_roi: bool = False,
        outcome_evaluator: Callable[[dict[str, Any] | None], tuple[bool, bool]] | None = None,
        validator: Callable[[dict[str, Any] | None], tuple[bool, bool]] | None = None,
        record_usage: bool = True,
    ) -> LLMResponse:
        """Send a chat completion request with sanitization, timeout, cancel_event, and CostGuard."""
        if not self.base_url:
            raise LLMClientError("Missing HEARTHPILOT_LLM_BASE_URL")
        if not self.api_key:
            raise LLMClientError("Missing HEARTHPILOT_LLM_API_KEY")

        est_in, est_out = estimate_chat_tokens(messages, max_tokens)
        allowed, reason = self.cost_guard.can_call(est_in, est_out)
        if not allowed:
            raise CostGuardTrippedError(reason)

        sanitized_messages = self._sanitize_messages(messages, own_names=own_names, opp_names=opp_names)
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": sanitized_messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
        }
        url = f"{self.base_url}/chat/completions"
        eff_timeout = self.timeout_sec if timeout_sec is None else float(timeout_sec)

        t0 = time.monotonic()
        try:
            response = self._post_with_cancel(url, payload, headers, eff_timeout, cancel_event)
        except LLMCancelledError as exc:
            if exc.dispatched:
                self.cost_guard.record_cancelled(input_tokens=est_in, output_tokens=0)
            raise
        except httpx.TimeoutException as exc:
            self.cost_guard.record_failure("请求超时", input_tokens=est_in, output_tokens=0)
            raise LLMClientError(f"LLM request timed out after {eff_timeout:.2f}s: {redact_secrets(str(exc), [self.api_key])}") from exc
        except httpx.HTTPError as exc:
            msg = redact_secrets(str(exc), [self.api_key])
            self.cost_guard.record_failure(f"网络错误: {type(exc).__name__}", input_tokens=est_in, output_tokens=0)
            raise LLMClientError(f"LLM HTTP transport error: {msg}") from exc

        elapsed = time.monotonic() - t0
        if response.status_code >= 400:
            body_preview = redact_secrets(response.text[:400], [self.api_key])
            self.cost_guard.record_failure(f"HTTP {response.status_code}", input_tokens=est_in, output_tokens=0)
            raise LLMClientError(f"LLM HTTP {response.status_code}: {body_preview}")

        try:
            data = response.json()
            content = str(data["choices"][0]["message"]["content"])
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            self.cost_guard.record_failure("响应结构异常", input_tokens=est_in, output_tokens=0)
            raise LLMClientError(f"Invalid chat completion payload: {exc}") from exc

        usage = data.get("usage") if isinstance(data, dict) else None
        est_content_out = max(1, math.ceil(len(content) / 3.0))
        in_tokens = _safe_token_int(usage.get("prompt_tokens") if isinstance(usage, dict) else None, est_in)
        out_tokens = _safe_token_int(usage.get("completion_tokens") if isinstance(usage, dict) else None, est_content_out)

        parsed: dict[str, Any] | None = None
        if expect_json:
            try:
                parsed = extract_json_object(content)
            except ValueError as exc:
                self.cost_guard.record_failure("JSON 解析失败", input_tokens=in_tokens, output_tokens=out_tokens)
                raise LLMClientError(f"Failed to parse JSON from LLM response: {exc}") from exc

        evaluator = validator if validator is not None else outcome_evaluator
        if evaluator is not None:
            try:
                changed_decision, fixed_low_fidelity = evaluator(parsed)
            except Exception as exc:
                if record_usage:
                    self.cost_guard.record_failure(
                        str(exc) or type(exc).__name__,
                        input_tokens=in_tokens,
                        output_tokens=out_tokens,
                    )
                raise
            if record_usage:
                self.cost_guard.record_success(
                    in_tokens,
                    out_tokens,
                    changed_decision=changed_decision,
                    fixed_low_fidelity=fixed_low_fidelity,
                    track_roi=True,
                )
        elif record_usage:
            self.cost_guard.record_success(in_tokens, out_tokens, track_roi=track_roi)

        return LLMResponse(
            content=content,
            parsed=parsed,
            model=str(data.get("model", self.model)) if isinstance(data, dict) else self.model,
            input_tokens=in_tokens,
            output_tokens=out_tokens,
            elapsed_sec=elapsed,
        )

    def chat_json(self, messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        """Convenience wrapper requiring and returning a parsed JSON dict."""
        kwargs["expect_json"] = True
        resp = self.chat(messages, **kwargs)
        assert resp.parsed is not None
        return resp.parsed
