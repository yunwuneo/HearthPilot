"""Cost, latency-error, and ROI circuit-breaker guard for Wild LLM fusion calls."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import os
import threading
import time
from typing import Any


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


@dataclass
class CostGuard:
    """Tracks match/session spend, error streaks, and ROI utility, tripping to local fallback."""

    max_usd_per_match: float = 0.05
    max_usd_per_session: float = 0.50
    max_calls_per_match: int = 12
    input_usd_per_1m: float = 0.50
    output_usd_per_1m: float = 2.00
    max_noop_streak: int = 6
    max_error_streak: int = 3

    match_calls: int = 0
    match_input_tokens: int = 0
    match_output_tokens: int = 0
    match_usd: float = 0.0

    session_calls: int = 0
    session_success_calls: int = 0
    session_effective_calls: int = 0
    session_input_tokens: int = 0
    session_output_tokens: int = 0
    session_usd: float = 0.0

    noop_streak: int = 0
    error_streak: int = 0
    tripped: bool = False
    trip_reason: str = ""
    trip_scope: str = ""  # "match" | "session" | ""
    recent_events: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=64))
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False, compare=False)

    @classmethod
    def from_env(
        cls,
        *,
        model: str | None = None,
        default_input_usd_per_1m: float | None = None,
        default_output_usd_per_1m: float | None = None,
        **overrides: Any,
    ) -> "CostGuard":
        """Construct CostGuard from HEARTHPILOT_* environment variables with optional model defaults."""
        in_default = 0.50 if default_input_usd_per_1m is None else float(default_input_usd_per_1m)
        out_default = 2.00 if default_output_usd_per_1m is None else float(default_output_usd_per_1m)
        if model and (default_input_usd_per_1m is None or default_output_usd_per_1m is None):
            from .llm_client import resolve_model_pricing

            pricing = resolve_model_pricing(model)
            if pricing is not None:
                if default_input_usd_per_1m is None:
                    in_default = pricing[0]
                if default_output_usd_per_1m is None:
                    out_default = pricing[1]

        kwargs: dict[str, Any] = {
            "max_usd_per_match": _env_float("HEARTHPILOT_MAX_USD_PER_MATCH", 0.05),
            "max_usd_per_session": _env_float("HEARTHPILOT_MAX_USD_PER_SESSION", 0.50),
            "max_calls_per_match": _env_int("HEARTHPILOT_MAX_CALLS_PER_MATCH", 12),
            "input_usd_per_1m": _env_float("HEARTHPILOT_LLM_INPUT_USD_PER_1M", in_default),
            "output_usd_per_1m": _env_float("HEARTHPILOT_LLM_OUTPUT_USD_PER_1M", out_default),
            "max_noop_streak": _env_int("HEARTHPILOT_ROI_MAX_NOOP_STREAK", 6),
            "max_error_streak": _env_int("HEARTHPILOT_MAX_ERROR_STREAK", 3),
        }
        kwargs.update({k: v for k, v in overrides.items() if v is not None})
        return cls(**kwargs)

    def estimate_cost(self, input_tokens: int, output_tokens: int) -> float:
        in_tok = max(0, int(input_tokens))
        out_tok = max(0, int(output_tokens))
        return (in_tok * self.input_usd_per_1m + out_tok * self.output_usd_per_1m) / 1_000_000.0

    def _trip(self, reason: str, scope: str) -> None:
        if not self.tripped:
            self.tripped = True
            self.trip_reason = reason
            self.trip_scope = scope

    def _check_budget_limits_locked(self, add_usd: float = 0.0, add_call: int = 0) -> tuple[bool, str]:
        if self.tripped:
            return False, self.trip_reason
        if self.max_calls_per_match >= 0 and self.match_calls + add_call > self.max_calls_per_match:
            reason = f"单局云端调用次数已达上限（{self.match_calls}/{self.max_calls_per_match}），已熔断回退本地模型"
            self._trip(reason, "match")
            return False, reason
        if self.max_usd_per_match >= 0 and self.match_usd + add_usd > self.max_usd_per_match + 1e-12:
            reason = (
                f"单局预估费用超出上限（当前 ${self.match_usd:.4f} + 预估 ${add_usd:.4f} "
                f"> 上限 ${self.max_usd_per_match:.4f}），已熔断回退本地模型"
            )
            self._trip(reason, "match")
            return False, reason
        if self.max_usd_per_session >= 0 and self.session_usd + add_usd > self.max_usd_per_session + 1e-12:
            reason = (
                f"本次会话累计预估费用超出上限（当前 ${self.session_usd:.4f} + 预估 ${add_usd:.4f} "
                f"> 上限 ${self.max_usd_per_session:.4f}），已熔断回退本地模型"
            )
            self._trip(reason, "session")
            return False, reason
        return True, ""

    def can_call(self, estimated_input_tokens: int = 0, estimated_output_tokens: int = 0) -> tuple[bool, str]:
        """Return (allowed, reason). Trips the guard immediately if a budget limit would be exceeded."""
        with self._lock:
            est_usd = self.estimate_cost(estimated_input_tokens, estimated_output_tokens)
            return self._check_budget_limits_locked(add_usd=est_usd, add_call=1)

    def record_success(
        self,
        input_tokens: int,
        output_tokens: int,
        *,
        changed_decision: bool = False,
        fixed_low_fidelity: bool = False,
        cost_usd: float | None = None,
        track_roi: bool = True,
    ) -> None:
        """Record a completed LLM call and evaluate budget/ROI circuit-breakers."""
        in_tok = max(0, int(input_tokens))
        out_tok = max(0, int(output_tokens))
        with self._lock:
            usd = self.estimate_cost(in_tok, out_tok) if cost_usd is None else max(0.0, float(cost_usd))
            self.match_calls += 1
            self.match_input_tokens += in_tok
            self.match_output_tokens += out_tok
            self.match_usd += usd

            self.session_calls += 1
            self.session_success_calls += 1
            self.session_input_tokens += in_tok
            self.session_output_tokens += out_tok
            self.session_usd += usd

            self.error_streak = 0
            effective = bool(changed_decision or fixed_low_fidelity)
            if track_roi:
                if effective:
                    self.session_effective_calls += 1
                    self.noop_streak = 0
                else:
                    self.noop_streak += 1

            self.recent_events.append(
                {
                    "ts": time.time(),
                    "ok": True,
                    "input_tokens": in_tok,
                    "output_tokens": out_tok,
                    "usd": usd,
                    "effective": effective if track_roi else None,
                }
            )

            if track_roi and self.max_noop_streak > 0 and self.noop_streak >= self.max_noop_streak:
                self._trip(
                    f"连续 {self.noop_streak} 次高保真调用均无收益重复认同本地 Top-1，触发 ROI 低效熔断并回退本地模型",
                    "session",
                )
            elif self.max_usd_per_session >= 0 and self.session_usd >= self.max_usd_per_session - 1e-12:
                self._trip(
                    f"本次会话累计预估费用已达上限（${self.session_usd:.4f}/${self.max_usd_per_session:.4f}），已熔断回退本地模型",
                    "session",
                )
            elif self.max_usd_per_match >= 0 and self.match_usd >= self.max_usd_per_match - 1e-12:
                self._trip(
                    f"单局预估费用已达上限（${self.match_usd:.4f}/${self.max_usd_per_match:.4f}），已熔断回退本地模型",
                    "match",
                )
            elif self.max_calls_per_match >= 0 and self.match_calls >= self.max_calls_per_match:
                self._trip(
                    f"单局云端调用次数已达上限（{self.match_calls}/{self.max_calls_per_match}），已熔断回退本地模型",
                    "match",
                )

    def record_roi(self, *, changed_decision: bool = False, fixed_low_fidelity: bool = False) -> None:
        """Update ROI outcome when decision impact is evaluated after record_success(..., track_roi=False)."""
        with self._lock:
            effective = bool(changed_decision or fixed_low_fidelity)
            if effective:
                self.session_effective_calls += 1
                self.noop_streak = 0
            else:
                self.noop_streak += 1
            if self.max_noop_streak > 0 and self.noop_streak >= self.max_noop_streak:
                self._trip(
                    f"连续 {self.noop_streak} 次高保真调用均无收益重复认同本地 Top-1，触发 ROI 低效熔断并回退本地模型",
                    "session",
                )

    def record_failure(
        self,
        reason: str = "",
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cost_usd: float | None = None,
    ) -> None:
        """Record a timeout, HTTP error, or JSON parse failure; trip after max_error_streak."""
        in_tok = max(0, int(input_tokens))
        out_tok = max(0, int(output_tokens))
        with self._lock:
            usd = self.estimate_cost(in_tok, out_tok) if cost_usd is None else max(0.0, float(cost_usd))
            self.match_calls += 1
            self.match_input_tokens += in_tok
            self.match_output_tokens += out_tok
            self.match_usd += usd

            self.session_calls += 1
            self.session_input_tokens += in_tok
            self.session_output_tokens += out_tok
            self.session_usd += usd

            self.error_streak += 1
            self.recent_events.append(
                {
                    "ts": time.time(),
                    "ok": False,
                    "reason": reason,
                    "input_tokens": in_tok,
                    "output_tokens": out_tok,
                    "usd": usd,
                }
            )

            if self.max_error_streak > 0 and self.error_streak >= self.max_error_streak:
                detail = f"（最近原因: {reason}）" if reason else ""
                self._trip(
                    f"连续 {self.error_streak} 次请求超时或解析失败{detail}，已熔断并回退本地模型",
                    "session",
                )
            elif self.max_usd_per_session >= 0 and self.session_usd >= self.max_usd_per_session - 1e-12:
                self._trip(
                    f"本次会话累计预估费用已达上限（${self.session_usd:.4f}/${self.max_usd_per_session:.4f}），已熔断回退本地模型",
                    "session",
                )
            elif self.max_usd_per_match >= 0 and self.match_usd >= self.max_usd_per_match - 1e-12:
                self._trip(
                    f"单局预估费用已达上限（${self.match_usd:.4f}/${self.max_usd_per_match:.4f}），已熔断回退本地模型",
                    "match",
                )
            elif self.max_calls_per_match >= 0 and self.match_calls >= self.max_calls_per_match:
                self._trip(
                    f"单局云端调用次数已达上限（{self.match_calls}/{self.max_calls_per_match}），已熔断回退本地模型",
                    "match",
                )

    def record_cancelled(
        self,
        input_tokens: int = 0,
        output_tokens: int = 0,
        *,
        cost_usd: float | None = None,
    ) -> None:
        """Record spend for a dispatched call cancelled mid-flight without incrementing error_streak."""
        in_tok = max(0, int(input_tokens))
        out_tok = max(0, int(output_tokens))
        with self._lock:
            usd = self.estimate_cost(in_tok, out_tok) if cost_usd is None else max(0.0, float(cost_usd))
            self.match_calls += 1
            self.match_input_tokens += in_tok
            self.match_output_tokens += out_tok
            self.match_usd += usd

            self.session_calls += 1
            self.session_input_tokens += in_tok
            self.session_output_tokens += out_tok
            self.session_usd += usd

            self.recent_events.append(
                {
                    "ts": time.time(),
                    "ok": False,
                    "cancelled": True,
                    "reason": "请求已抢占取消",
                    "input_tokens": in_tok,
                    "output_tokens": out_tok,
                    "usd": usd,
                }
            )

            if self.max_usd_per_session >= 0 and self.session_usd >= self.max_usd_per_session - 1e-12:
                self._trip(
                    f"本次会话累计预估费用已达上限（${self.session_usd:.4f}/${self.max_usd_per_session:.4f}），已熔断回退本地模型",
                    "session",
                )
            elif self.max_usd_per_match >= 0 and self.match_usd >= self.max_usd_per_match - 1e-12:
                self._trip(
                    f"单局预估费用已达上限（${self.match_usd:.4f}/${self.max_usd_per_match:.4f}），已熔断回退本地模型",
                    "match",
                )
            elif self.max_calls_per_match >= 0 and self.match_calls >= self.max_calls_per_match:
                self._trip(
                    f"单局云端调用次数已达上限（{self.match_calls}/{self.max_calls_per_match}），已熔断回退本地模型",
                    "match",
                )

    def reset_match(self) -> None:
        """Reset per-match counters at match boundaries, clearing match-scoped trips if session allows."""
        with self._lock:
            self.match_calls = 0
            self.match_input_tokens = 0
            self.match_output_tokens = 0
            self.match_usd = 0.0
            if self.tripped and self.trip_scope == "match":
                self.tripped = False
                self.trip_reason = ""
                self.trip_scope = ""

    def reset_session(self) -> None:
        """Reset all match and session counters and clear any tripped state."""
        with self._lock:
            self.match_calls = 0
            self.match_input_tokens = 0
            self.match_output_tokens = 0
            self.match_usd = 0.0
            self.session_calls = 0
            self.session_success_calls = 0
            self.session_effective_calls = 0
            self.session_input_tokens = 0
            self.session_output_tokens = 0
            self.session_usd = 0.0
            self.noop_streak = 0
            self.error_streak = 0
            self.tripped = False
            self.trip_reason = ""
            self.trip_scope = ""
            self.recent_events.clear()

    def roi_rate(self) -> float:
        with self._lock:
            if self.session_success_calls <= 0:
                return 0.0
            return self.session_effective_calls / self.session_success_calls

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            roi = (
                self.session_effective_calls / self.session_success_calls
                if self.session_success_calls > 0
                else 0.0
            )
            return {
                "tripped": self.tripped,
                "trip_reason": self.trip_reason,
                "trip_scope": self.trip_scope,
                "match_calls": self.match_calls,
                "max_calls_per_match": self.max_calls_per_match,
                "match_input_tokens": self.match_input_tokens,
                "match_output_tokens": self.match_output_tokens,
                "match_usd": round(self.match_usd, 6),
                "max_usd_per_match": self.max_usd_per_match,
                "session_calls": self.session_calls,
                "session_success_calls": self.session_success_calls,
                "session_effective_calls": self.session_effective_calls,
                "session_input_tokens": self.session_input_tokens,
                "session_output_tokens": self.session_output_tokens,
                "session_usd": round(self.session_usd, 6),
                "max_usd_per_session": self.max_usd_per_session,
                "noop_streak": self.noop_streak,
                "max_noop_streak": self.max_noop_streak,
                "error_streak": self.error_streak,
                "max_error_streak": self.max_error_streak,
                "roi_rate": round(roi, 4),
            }
