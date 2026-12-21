"""The AI reads one chart screenshot: symbol, timeframe, direction, entry bar and price, stop.

One call per picture on the deep model from Settings, with its own daily counter
(``reader.max_reads_per_day``) — never the trade-review allowance. What it reads is only a first
draft: every mark is snapped to a stored bar and waits for you to confirm it.
"""
from __future__ import annotations

import base64
import json
import re
from typing import Callable

PROMPT = """This is a screenshot of a trading chart. The trader has marked ONE trade on it (an arrow, a line,
a box, a label such as "buy"/"sell"/"entry"/"SL", or a long/short position tool).

Read it and reply with ONLY one JSON object, no other text:
{"symbol": "<the instrument name as written on the chart, e.g. GOLDM1!, NSE:TITAN, NIFTY 50>",
 "exchange": "NSE" | "MCX" | "BSE" | null,
 "timeframe": "1h" | "4h" | "day" | "week" | "<other, as written>",
 "direction": "long" | "short",
 "entry_date": "YYYY-MM-DD",
 "entry_time": "HH:MM" | null,
 "entry_price": <number> | null,
 "stop_price": <number> | null,
 "target_price": <number> | null,
 "confidence": <0-100, how sure you are of the entry bar>,
 "notes": "<one short sentence: what the trader marked and anything unclear>"}

Rules: read the entry date and time from the time axis under the marked candle; if the axis shows no year, use
the most recent year that fits. Read prices from the price axis or the labels. Use null for anything you cannot
read. Never guess a number you cannot see."""

DIRECTIONS = {"long", "short"}


def _default_call(data: bytes, mime: str) -> tuple[str, str]:
    from langchain_core.messages import HumanMessage

    from backend.settings_manager import get_llm_config
    from tradingagents.llm_clients import create_llm_client
    cfg = get_llm_config()
    model = cfg["deep_think_llm"]
    llm = create_llm_client(provider=cfg["llm_provider"], model=model, max_tokens=800).get_llm()
    url = f"data:{mime};base64,{base64.b64encode(data).decode()}"
    reply = llm.invoke([HumanMessage(content=[{"type": "text", "text": PROMPT},
                                              {"type": "image_url", "image_url": {"url": url}}])])
    content = reply.content if hasattr(reply, "content") else str(reply)
    if isinstance(content, list):
        content = "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in content)
    return str(content), model


def _num(v) -> float | None:
    try:
        f = float(str(v).replace(",", ""))
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None


def parse(text: str) -> dict:
    """The JSON object in the reply, cleaned; raises ValueError when there is none."""
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise ValueError("the AI reply had no JSON")
    raw = json.loads(m.group(0))
    tf = str(raw.get("timeframe") or "").lower().replace(" ", "")
    tf = {"60": "1h", "60m": "1h", "1hr": "1h", "1hour": "1h", "h1": "1h", "240": "4h", "4hr": "4h", "h4": "4h",
          "d": "day", "1d": "day", "daily": "day", "1day": "day",
          "w": "week", "1w": "week", "1wk": "week", "weekly": "week", "1week": "week"}.get(tf, tf)
    date_ = str(raw.get("entry_date") or "")[:10]
    time_ = raw.get("entry_time")
    time_ = str(time_)[:5] if time_ and re.match(r"^\d{1,2}:\d{2}", str(time_)) else None
    if time_ and len(time_) == 4:
        time_ = "0" + time_
    direction = str(raw.get("direction") or "").lower()
    conf = raw.get("confidence")
    return {
        "symbol": (str(raw["symbol"]).strip() if raw.get("symbol") else None),
        "exchange": raw.get("exchange"), "timeframe": tf or None,
        "direction": direction if direction in DIRECTIONS else None,
        "entry_date": date_ if re.match(r"^\d{4}-\d{2}-\d{2}$", date_) else None,
        "entry_time": time_, "entry_price": _num(raw.get("entry_price")),
        "stop_price": _num(raw.get("stop_price")), "target_price": _num(raw.get("target_price")),
        "confidence": int(conf) if isinstance(conf, (int, float)) else None,
        "notes": str(raw.get("notes") or "")[:300],
    }


def read(data: bytes, mime: str, call: Callable[[bytes, str], tuple[str, str]] | None = None) -> tuple[dict, str]:
    text, model = (call or _default_call)(data, mime)
    return parse(text), model
