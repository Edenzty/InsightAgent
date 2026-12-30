"""Summarize actual run events across attempts, without re-counting checkpoint history."""

from decimal import Decimal
import re


def prices(input_rate=None, output_rate=None):
    """CNY per million tokens. No implicit public price or current tariff."""
    if input_rate is None and output_rate is None:
        return None
    if not all(
        isinstance(v, str) and re.fullmatch(r"\d{1,8}(?:\.\d{1,8})?", v)
        for v in (input_rate, output_rate)
    ):
        raise ValueError("Supply both token prices as nonnegative decimal numbers")
    return {"input": input_rate, "output": output_rate}


def summarize(events, registered):
    """Use chronological events from all attempts. Missing provider usage is not zero cost."""
    calls = []
    current = {}
    tools = {}
    for event in events:
        attempt, kind, p = event["attempt"], event["kind"], event["payload"]
        if kind == "model_started":
            call = {
                "attempt": attempt,
                "type": "model",
                "name": p.get("model") or p["provider"],
                "provider": p["provider"],
                "elapsed_ms": None,
                "status": "unconfirmed",
                "input_tokens": None,
                "output_tokens": None,
                "estimated_cny": None,
                "rates": p.get("rates"),
            }
            current[attempt] = call
            calls.append(call)
        elif kind == "model_output" and attempt in current:
            call = current[attempt]
            usage = p.get("usage") or {}
            if all(
                type(usage.get(k)) is int and usage[k] >= 0
                for k in ("input_tokens", "output_tokens")
            ):
                for k in ("input_tokens", "output_tokens"):
                    call[k] = (call[k] or 0) + usage[k]
        elif kind in ("model_finished", "model_failed") and attempt in current:
            call = current.pop(attempt)
            call["status"] = "ok" if kind == "model_finished" else "error"
            call["elapsed_ms"] = p.get("elapsed_ms")
        elif kind == "tool_started":
            call = {
                "attempt": attempt,
                "type": "tool",
                "name": p["tool"],
                "status": "unconfirmed",
                "elapsed_ms": None,
            }
            tools[attempt, p["step"]] = call
            calls.append(call)
        elif kind == "tool_finished":
            call = tools.pop((attempt, p["step"]), None)
            if call:
                call.update(status=p["status"], elapsed_ms=p.get("elapsed_ms"))

    online = [c for c in calls if c.get("provider") == "deepseek"]
    known = [c for c in online if c["input_tokens"] is not None]
    total = Decimal(0)
    priced = 0
    for call in known:
        rates = call["rates"]
        if rates:
            cost = (
                sum(
                    Decimal(rates[k]) * call[k + "_tokens"] for k in ("input", "output")
                )
                / 1_000_000
            )
            call["estimated_cny"] = format(cost, "f")
            total += cost
            priced += 1
    complete = registered == len(online) == priced
    return {
        "registered": registered,
        "usage_count": len(known),
        "priced_count": priced,
        "input_tokens": sum(c["input_tokens"] for c in known),
        "output_tokens": sum(c["output_tokens"] for c in known),
        "estimated_cny": format(total, "f") if complete else None,
        "calls": calls,
    }
