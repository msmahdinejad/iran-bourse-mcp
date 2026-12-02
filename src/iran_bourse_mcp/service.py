"""High-level, agent-facing operations. Each public coroutine maps 1:1 to an MCP tool."""

from __future__ import annotations

import asyncio
import datetime as dt
import re
import time
from typing import Any

from . import (
    calendar_events,
    commodity,
    derivatives,
    energy,
    screener,
    shape,
    status,
    technical,
    toplists,
)
from . import codal_reports as cr
from . import funds as fundmod
from . import indices as indexmod
from . import market as marketfeed
from .api import CODAL_SITE, TseApi
from .client import Http, NotAvailable, UpstreamError
from .dates import (
    HOLIDAY_SOURCE,
    DateError,
    day_status,
    fmt_date,
    fmt_time,
    from_date,
    holiday_name,
    holidays_published_for,
    is_session_hours,
    is_trading_day,
    is_trading_weekday,
    jdate,
    next_session,
    parse_date,
    parse_time,
    previous_trading_day,
    tehran_now,
    to_date,
    upcoming_holidays,
)
from .resolver import FLOW_NAMES, Instrument, Resolver
from .text import ascii_digits, clean, match_key

MARKET_FLOW = {"bourse": 1, "fara": 2, "fara-bourse": 2, "ifb": 2}
MAX_ROWS = 5000
QUEUE_CANDIDATES = 400  # every limit-locked symbol (about 200 on a strong day); one BestLimits call each
PAST_QUEUE_BOOKS = 250  # past day: order-book histories read (each about 170 KB gzipped), largest traded value first
PAST_MEMO_ENTRIES = 5000  # per-symbol results of past days kept in memory (they never change)
TECHNICAL_MAX_DAYS = 250
CODAL_SCAN_PAGES = 8  # pages of 20 filings read while a title filter is looking for matches
CODAL_STATEMENTS = 6  # Codal letter type: financial statements (ن-۱۰)
CODAL_MONTHLY = 58  # Codal letter type: monthly activity report (ن-۳۰)
MAX_TABLE_ROWS = 160  # rows returned per Codal table
SECTION_TIMEOUT = 8.0  # seconds an optional symbol_overview section may take before it is reported as unavailable
SESSION_WINDOW = (83000, 123500)  # HHMMSS: pre-open through just after close
SESSION_CLOSE = 123000


class InputError(ValueError):
    """Bad tool arguments (reported to the agent as a normal tool error)."""


def _flow(market: str | None) -> int:
    if market is None:
        return 1
    flow = MARKET_FLOW.get(str(market).strip().lower())
    if flow is None:
        raise InputError("market must be 'bourse' or 'fara'.")
    return flow


def _check_type(security_type: str | None) -> None:
    try:
        marketfeed.check_security_type(security_type)
    except ValueError as exc:
        raise InputError(str(exc)) from exc


def _calendar_check(now: dt.datetime, as_of: dict | None) -> str | None:
    """Say so when the holiday calendar and the exchange's own latest-session date disagree (heuristic, text only)."""
    last = (as_of or {}).get("date")
    today = now.date()
    if not last:
        return None
    if is_trading_day(today) and now.hour >= 10 and last < today.isoformat():
        return (
            f"The calendar says today is a trading day, but the exchange's newest market data is from {last}: "
            "today may be an unannounced closure. Trust the exchange."
        )
    if holiday_name(today) and last == today.isoformat():
        return "The calendar lists today as a public holiday, but the exchange published data for today: the calendar may be outdated."
    return None


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, int(value)))


def _today_deven() -> int:
    return from_date(tehran_now().date())


def _date_arg(value: str | int | None) -> int | None:
    if value in (None, ""):
        return None
    try:
        return parse_date(value)
    except DateError as exc:
        raise InputError(str(exc)) from exc


def _time_arg(value: str | int | None) -> int | None:
    try:
        return parse_time(value)
    except DateError as exc:
        raise InputError(str(exc)) from exc


class Bourse:
    """Facade over :class:`TseApi` implementing every tool."""

    def __init__(self, http: Http | None = None) -> None:
        self.http = http or Http()
        self.api = TseApi(self.http)
        self.resolver = Resolver(self.api)
        self.market_source = "tsetmc"
        self._past_memo: dict[tuple, Any] = {}

    async def aclose(self) -> None:
        await self.http.aclose()

    # ------------------------------------------------------------------ shared helpers
    async def _inst(self, symbol: str) -> Instrument:
        return await self.resolver.resolve(symbol)

    async def _latest_deven(self, ins: str) -> int:
        closing = await self.api.closing_info(ins)
        deven = int(closing.get("dEven") or 0)
        if deven:
            return deven
        overview = await self.api.market_overview(1)
        return int(overview.get("marketActivityDEven") or from_date(tehran_now().date()))

    async def _limits(self, ins: str, deven: int, info: dict | None = None) -> tuple[float | None, float | None]:
        try:
            rows = await self.api.thresholds(ins, deven)
        except NotAvailable:
            rows = []
        upper, lower = shape.thresholds_on(rows, deven)
        if upper is not None or lower is not None:
            return upper, lower
        if info is None:
            info = await self.api.instrument_info(ins)
        thr = info.get("staticThreshold") or {}
        return shape._f(thr.get("psGelStaMax")), shape._f(thr.get("psGelStaMin"))

    async def _official_day(self, ins: str, deven: int) -> dict | None:
        rows = await self.api.daily_prices(ins)
        for row in rows:
            if int(row.get("dEven") or 0) == deven:
                return row
        return None

    # ------------------------------------------------------------------ market level
    async def market_status(self) -> dict:
        now = tehran_now()
        overview, dates, server_time = await asyncio.gather(
            self.api.market_overview(1),
            self.api.market_dates(),
            self.api.server_time(),
            return_exceptions=True,
        )
        today = now.date()
        result: dict[str, Any] = {
            "tehran_time": now.strftime("%Y-%m-%d %H:%M:%S"),
            "tehran_jdate": jdate(from_date(today)),
            "weekday": now.strftime("%A"),
            "is_trading_weekday": is_trading_weekday(today),
            "holiday": holiday_name(today),
            "is_trading_day": is_trading_day(today),
            "day_status": day_status(now),
            "within_session_hours": is_session_hours(now),
            "session": "Saturday-Wednesday 09:00-12:30 Asia/Tehran, closed on official public holidays and on days the exchange closes without notice",
            "next_session": next_session(now),
            "upcoming_holidays": upcoming_holidays(today),
            "holiday_calendar": {
                "source": HOLIDAY_SOURCE,
                "covers_this_year": holidays_published_for(today),
                "note": None
                if holidays_published_for(today)
                else "This Jalali year is not in the published holiday table: only the fixed Solar Hijri holidays are known, religious holidays are not.",
            },
        }
        if not isinstance(overview, Exception):
            result["bourse"] = shape.shape_overview(overview)
            note = _calendar_check(now, result["bourse"].get("as_of"))
            if note:
                result["calendar_check"] = note
        if not isinstance(dates, Exception):
            result["gateway"] = [
                {"market": clean(d.get("stockType")), "open_time": d.get("openTime"), "close_time": d.get("closeTime"), "is_open": d.get("isOpen")}
                for d in dates
            ]
        if not isinstance(server_time, Exception):
            result["exchange_server_time"] = str(server_time).strip()
        return result

    async def market_overview(self, market: str = "bourse") -> dict:
        flow = _flow(market)
        overview = await self.api.market_overview(flow)
        return {"market": "bourse" if flow == 1 else "fara-bourse", **shape.shape_overview(overview)}

    async def indices(self, market: str = "bourse", only_selected: bool = False) -> dict:
        flow = _flow(market)
        rows = [shape.shape_index_row(r) for r in await self.api.indices(flow)]
        headline = [r for r in rows if r["headline"]]
        industries = [r for r in rows if not r["headline"]]
        industries.sort(key=lambda r: r["change_pct"] if r["change_pct"] is not None else -999, reverse=True)
        return {
            "market": "bourse" if flow == 1 else "fara-bourse",
            "headline_indices": headline,
            "industry_indices": [] if only_selected else industries,
        }

    async def _market_rows(self) -> tuple[list[dict], str]:
        """Every instrument as a shaped row, from the exchange's market-watch feed (about 3,700 rows).

        If that feed is unavailable the TSE gateway's 582 ordinary shares are used instead, and the source says so.
        """
        try:
            feed = await self.api.market_watch_all()
        except (NotAvailable, UpstreamError):
            feed = []
        if not feed:
            return [shape.shape_watch_row(r) for r in await self.api.market_watch()], "tse-gateway"
        static, gateway = await asyncio.gather(self.api.static_data(), self.api.market_watch(), return_exceptions=True)
        industries = {} if isinstance(static, Exception) else marketfeed.industry_names(static)
        extras = {} if isinstance(gateway, Exception) else {g.get("instrumentId"): marketfeed.gateway_extras(g) for g in gateway}
        return [marketfeed.shape_market_row(r, industries=industries, gateway=extras.get(r.get("insID"))) for r in feed], "tsetmc"

    async def _watch_universe(
        self,
        market_name: str | None = None,
        security_type: str | None = None,
        industry: str | None = None,
        board: str | None = None,
        min_value: float = 0,
        only_traded: bool = True,
    ) -> tuple[int, list[dict]]:
        """Shaped market rows after the common universe filters; returns (all rows, kept rows)."""
        _check_type(security_type)
        rows, self.market_source = await self._market_rows()
        total = len(rows)

        def contains(haystack: str | None, needle: str | None) -> bool:
            return needle is None or match_key(needle) in match_key(haystack)

        if market_name:
            want_fara = _flow(market_name) == 2
            rows = [r for r in rows if _is_fara(r) == want_fara]
        rows = [
            r
            for r in rows
            if marketfeed.security_type_matches(r["security_type"], security_type)
            and contains(r["industry"], industry)
            and contains(r["board"], board)
            and (r["value"] or 0) >= min_value
            and (not only_traded or (r["volume"] or 0) > 0)
        ]
        return total, rows

    async def market_watch(
        self,
        market: str | None = None,
        security_type: str | None = "سهام",
        industry: str | None = None,
        board: str | None = None,
        min_value: float = 0,
        only_traded: bool = True,
        sort_by: str = "value",
        descending: bool = True,
        limit: int = 50,
        detail: str = "compact",
    ) -> dict:
        if sort_by not in shape.WATCH_SORT_KEYS:
            raise InputError(f"sort_by must be one of {sorted(shape.WATCH_SORT_KEYS)}")
        total, rows = await self._watch_universe(market, security_type, industry, board, min_value, only_traded)
        key = shape.WATCH_SORT_KEYS[sort_by]
        rows.sort(key=lambda r: (r[key] is None, -(r[key] or 0) if descending else (r[key] or 0)))
        matched = len(rows)
        rows = rows[: _clamp(limit, 1, 700)]
        if detail != "full":
            rows = [_compact_watch(r) for r in rows]
        else:
            rows = [{k: v for k, v in r.items() if k != "book"} for r in rows]
        note = None
        if not rows and only_traded:
            note = await self._idle_note("market_snapshot(date=<that day>) gives its end-of-day table.")
        return {
            "total_instruments": total, "source": self.market_source, "matched": matched, "returned": len(rows),
            "sorted_by": sort_by, "rows": rows, "units": "rial", "note": note,
        }

    async def _idle_note(self, hint: str) -> str | None:
        """The explanation for an empty live list when nothing has traded yet today (see ``status.idle_market_note``)."""
        now = tehran_now()
        try:
            rows, _ = await self._market_rows()
        except (NotAvailable, UpstreamError):
            rows = []
        traded = sum(1 for r in rows if (r["volume"] or 0) > 0)
        last = from_date(previous_trading_day(now.date()))
        return status.idle_market_note(day_status(now), traded, fmt_date(last), jdate(last), hint)

    async def _instrument_index(self) -> dict[str, str]:
        """instrumentId (as used by the TSE gateway) -> insCode (as used by the cdn API).

        Built from the end-of-day table. During the session today's table is still empty, so walk
        back to the most recent day that has rows (the ids are stable across days).
        """
        cached = getattr(self, "_index_cache", None)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        overview = await self.api.market_overview(1)
        today = to_date(int(overview.get("marketActivityDEven") or from_date(tehran_now().date())))
        rows: list[dict] = []
        for back in range(8):
            rows = await self.api.prices_on_day(from_date(today - dt.timedelta(days=back)))
            if rows:
                break
        index = {r["instrumentID"]: str(r["insCode"]) for r in rows if r.get("instrumentID") and r.get("insCode")}
        self._index_cache = (time.monotonic() + 6 * 3600, index)
        return index

    async def _client_flows_by_instrument(self, rows: list[dict] | None = None) -> dict[str, dict]:
        """instrumentId -> raw client-type row. Rows from the exchange feed carry their insCode; gateway rows are joined through the daily table."""
        flows = await self.api.client_type_all()
        by_code = {str(f["insCode"]): f for f in flows}
        if rows is not None and all(r.get("ins_code") for r in rows):
            return {r["instrument_id"]: by_code[r["ins_code"]] for r in rows if r["ins_code"] in by_code}
        index = await self._instrument_index()
        by_ins = {v: k for k, v in index.items()}
        return {by_ins[code]: f for code, f in by_code.items() if code in by_ins}

    async def _confirm_queues(self, rows: list[dict], side: str) -> list[dict]:
        """Fetch the real order book of limit-locked candidates and keep genuine queues.

        The gateway's top-of-book fields cannot confirm a queue (and are unreliable outside the session),
        so queue presence and size come from BestLimits. On a strong day about 200 symbols sit at the upper limit, so this makes up to
        that many calls (cached, six in flight): expect around ten seconds.
        """
        index = await self._instrument_index() if any(not r.get("ins_code") for r in rows) else {}
        code_of = lambda r: r.get("ins_code") or index.get(r["instrument_id"])  # noqa: E731
        flag = "at_upper_limit" if side == "buy" else "at_lower_limit"
        candidates = sorted((r for r in rows if r[flag] and code_of(r)), key=lambda r: r["value"] or 0, reverse=True)[:QUEUE_CANDIDATES]
        books = await asyncio.gather(*(self.api.best_limits(code_of(r)) for r in candidates), return_exceptions=True)
        wanted = "buy_queue" if side == "buy" else "sell_queue"
        out = []
        for row, book in zip(candidates, books, strict=True):
            if isinstance(book, Exception):
                continue
            shaped = shape.shape_order_book(book, row["price_limits"]["upper"], row["price_limits"]["lower"])
            if shaped["queue"]["state"] == wanted:
                out.append({**row, "queue_volume": shaped["queue"]["queue_volume"], "queue_orders": shaped["queue"]["queue_orders"], "queue_value": shaped["queue"]["queue_value"]})
        out.sort(key=lambda r: r["queue_value"], reverse=True)
        return out

    async def top_movers(
        self,
        kind: str = "gainers",
        market: str | None = None,
        security_type: str | None = "سهام",
        limit: int = 20,
        date: str | int | None = None,
    ) -> dict:
        kinds = {
            "gainers", "losers", "value", "volume", "trades",
            "buy_queue", "sell_queue", "real_inflow", "real_outflow", "real_buyer_power",
        }
        if kind not in kinds:
            raise InputError(f"kind must be one of {sorted(kinds)}")
        deven = _date_arg(date)
        past_note = None
        if deven is not None:
            if kind not in ("buy_queue", "sell_queue"):
                raise InputError(
                    "date works only with kind='buy_queue' or 'sell_queue'. For other rankings of a past day use "
                    "market_snapshot(date=..., sort_by='change_pct' | 'value' | 'volume' | 'trades')."
                )
            today = _today_deven()
            if deven > today:
                raise InputError(f"date {fmt_date(deven)} is in the future (today is {fmt_date(today)} in Tehran).")
            if deven < today:
                return await self._past_queues(kind, deven, market, security_type, _clamp(limit, 1, 100))
            past_note = "date is today: these are the live queues (the same as without date)."
        watch = await self.market_watch(
            market=market, security_type=security_type, only_traded=True, sort_by="value", limit=700, detail="full"
        )
        rows = watch["rows"]
        limit = _clamp(limit, 1, 100)

        if kind in ("gainers", "losers"):
            rows.sort(key=lambda r: (r["close_pct"] if r["close_pct"] is not None else 0, r["value"] or 0), reverse=(kind == "gainers"))
        elif kind in ("value", "volume", "trades"):
            rows.sort(key=lambda r: r[kind] or 0, reverse=True)
        elif kind in ("buy_queue", "sell_queue"):
            rows = await self._confirm_queues(rows, "buy" if kind == "buy_queue" else "sell")
        else:
            flows = await self._client_flows_by_instrument(rows)
            enriched = []
            for r in rows:
                f = flows.get(r["instrument_id"])
                if not f:
                    continue
                buy_v, sell_v = shape._f(f.get("buy_I_Volume")) or 0, shape._f(f.get("sell_I_Volume")) or 0
                buy_c, sell_c = shape._f(f.get("buy_CountI")) or 0, shape._f(f.get("sell_CountI")) or 0
                net = buy_v - sell_v
                vwap = r["vwap"] or r["last"] or 0
                power = shape._safe_div(shape._safe_div(buy_v, buy_c), shape._safe_div(sell_v, sell_c))
                enriched.append(
                    {
                        **r,
                        "real_net_volume": int(net),
                        "real_net_value_estimated": int(net * vwap),
                        "real_buyer_power": shape._r(power),
                        "real_buyers": int(buy_c),
                        "real_sellers": int(sell_c),
                    }
                )
            rows = enriched
            if kind == "real_inflow":
                rows.sort(key=lambda r: r["real_net_value_estimated"], reverse=True)
            elif kind == "real_outflow":
                rows.sort(key=lambda r: r["real_net_value_estimated"])
            else:  # real_buyer_power
                rows = [r for r in rows if r["real_buyer_power"] is not None and (r["value"] or 0) > 5e9]
                rows.sort(key=lambda r: r["real_buyer_power"], reverse=True)

        out = [
            _compact_watch(r, extra=("real_net_volume", "real_net_value_estimated", "real_buyer_power", "real_buyers", "real_sellers", "queue_volume", "queue_orders", "queue_value"))
            for r in rows[:limit]
        ]
        notes = []
        if kind.startswith("real"):
            notes.append("real_* values are estimates: net real volume x symbol VWAP.")
        if past_note:
            notes.append(past_note)
        if not out:
            hint = (
                f"pass that date with kind='{kind}' for the queues at that session's close."
                if kind in ("buy_queue", "sell_queue")
                else "market_snapshot(date=<that day>) ranks that session's end-of-day table."
            )
            idle = await self._idle_note(hint)
            if idle:
                notes.insert(0, idle)
        return {"kind": kind, "count": len(out), "rows": out, "note": " ".join(notes) or None}

    async def _past_queues(self, kind: str, deven: int, market: str | None, security_type: str | None, limit: int) -> dict:
        """Queues at the close of a past session: whole-market end-of-day table -> official limits -> rebuilt order book."""
        _check_type(security_type)
        want_fara = None if market is None else _flow(market) == 2
        side = "buy" if kind == "buy_queue" else "sell"
        head = {"kind": kind, "date": fmt_date(deven), "jdate": jdate(deven)}
        table = await self.api.prices_on_day(deven)
        if sum(1 for r in table if r.get("zTotTran")) < 20:
            return {
                **head, "count": 0, "confirmed": 0, "rows": [], "candidates": None, "method": None, "units": None,
                "note": f"The exchange has no end-of-day table for {fmt_date(deven)}: it was not a trading day (weekend, public holiday or closure).",
            }
        try:
            live = {r["instrument_id"]: r for r in (await self._market_rows())[0]}
        except (NotAvailable, UpstreamError):
            live = {}

        def wanted(raw: dict) -> bool:
            row = live.get(raw.get("instrumentID"))
            kind_of = row["security_type"] if row else marketfeed.type_from_instrument_id(raw.get("instrumentID"))
            if not marketfeed.security_type_matches(kind_of, security_type):
                return False
            return want_fara is None or (row is not None and _is_fara(row) == want_fara)

        universe = [r for r in table if r.get("zTotTran") and wanted(r)]
        extremes = shape.limit_close_candidates(universe, side)
        checked = extremes[:QUEUE_CANDIDATES]

        async def limits_of(raw: dict) -> tuple[float | None, float | None]:
            key = ("limits", str(raw["insCode"]), deven)
            if key not in self._past_memo:
                rows = await self.api.thresholds(str(raw["insCode"]), deven, ttl=0)  # small, but hundreds: kept in the memo, not the cache
                self._past_memo[key] = shape.thresholds_on(rows, deven)
            return self._past_memo[key]

        limits = await asyncio.gather(*(limits_of(r) for r in checked), return_exceptions=True)
        errors = sum(1 for item in limits if isinstance(item, Exception))
        at_limit = []
        for raw, item in zip(checked, limits, strict=True):
            if isinstance(item, Exception):
                continue
            upper, lower = item
            last = shape._f(raw.get("pDrCotVal"))
            if last is not None and ((side == "buy" and upper and last >= upper) or (side == "sell" and lower and last <= lower)):
                at_limit.append((raw, upper, lower))
        books = at_limit[:PAST_QUEUE_BOOKS]

        async def close_of(raw: dict, upper: float | None, lower: float | None) -> dict:
            key = ("close", str(raw["insCode"]), deven)
            if key not in self._past_memo:
                history = await self.api.best_limits_history(str(raw["insCode"]), deven, ttl=0)  # about 2.5 MB: reduced, not cached
                snapshots = shape.reconstruct_book(history)
                self._past_memo[key] = shape.queue_at_close(snapshots, upper, lower, close=SESSION_CLOSE, start=SESSION_WINDOW[0])
            return self._past_memo[key]

        closes = await asyncio.gather(*(close_of(*item) for item in books), return_exceptions=True)
        if len(self._past_memo) > PAST_MEMO_ENTRIES:
            self._past_memo.clear()
        confirmed = []
        for (raw, upper, lower), result in zip(books, closes, strict=True):
            if isinstance(result, Exception):
                errors += 1
                continue
            if result["state"] != kind:
                continue
            row = live.get(raw.get("instrumentID")) or {}
            close, last, yesterday = shape._f(raw.get("pClosing")), shape._f(raw.get("pDrCotVal")), shape._f(raw.get("priceYesterday"))
            confirmed.append(
                {
                    "symbol": clean(raw.get("lVal18AFC")),
                    "name": clean(raw.get("lVal30")),
                    "industry": row.get("industry"),
                    "last": last,
                    "last_pct": shape.pct_change(last, yesterday),
                    "close": close,
                    "close_pct": shape.pct_change(close, yesterday),
                    "yesterday": yesterday,
                    "volume": shape._i(raw.get("qTotTran5J")),
                    "value": shape._i(raw.get("qTotCap")),
                    "trades": shape._i(raw.get("zTotTran")),
                    "price_limits": {"upper": upper, "lower": lower},
                    "queue_volume": result["queue_volume"],
                    "queue_orders": result["queue_orders"],
                    "queue_value": result["queue_value"],
                    "book_time": result["book_time"],
                    "queue_since": result["queue_since"],
                    "held_last_30_minutes": result["held_last_30_minutes"],
                }
            )
        confirmed.sort(key=lambda r: r["queue_value"] or 0, reverse=True)
        notes = []
        if len(extremes) > len(checked) or len(at_limit) > len(books):
            notes.append(
                f"Capped: only the {len(books)} candidates with the largest traded value were checked against the order book; "
                "smaller queues may be missing. Narrow with market or security_type."
            )
        if errors:
            notes.append(f"{errors} candidate(s) could not be checked (upstream error) and are left out.")
        extreme = "high, above" if side == "buy" else "low, below"
        return {
            **head,
            "count": min(len(confirmed), limit),
            "confirmed": len(confirmed),
            "rows": confirmed[:limit],
            "candidates": {
                "traded_instruments": len(universe),
                "last_trade_at_day_extreme": len(extremes),
                "limits_checked": len(checked),
                "closed_at_official_limit": len(at_limit),
                "order_books_checked": len(books),
            },
            "method": (
                f"Past session: candidates are the instruments whose last trade that day was the day's {extreme} the previous "
                "close, from the exchange's end-of-day table of the whole market (one request). Their official price limits of that "
                "day are read (GetStaticThreshold); those whose last trade was at the limit are confirmed against the day's "
                "order-book history (BestLimits/{insCode}/{date}) rebuilt up to 12:30:00. queue_* is the queue at the close "
                "(book_time: the last order-book event before it); queue_since is when the final unbroken queue began (looked for "
                "from 08:30, pre-open included); held_last_30_minutes: it held from 12:00 to the close. An instrument that did not "
                "trade at all that day is not in the exchange's table and is not found."
            ),
            "units": "prices and values in rial, volumes in shares",
            "note": " ".join(notes) or None,
        }

    # ------------------------------------------------------------------ screener
    async def _trading_day_tables(self, today: int, depth: int) -> list[tuple[int, list[dict]]]:
        """End-of-day market tables of the ``depth`` trading days before ``today`` (newest first).

        Thursday and Friday are skipped without a request; other non-trading days (public holidays) come back
        empty or nearly empty and are skipped after the fact, so a few extra tables may be fetched around holidays.
        """
        found: list[tuple[int, list[dict]]] = []
        cursor, budget = to_date(today), depth * 2 + 30
        while len(found) < depth and budget > 0:
            batch: list[int] = []
            while len(batch) < max(depth - len(found), 3) and budget > 0:
                cursor -= dt.timedelta(days=1)
                budget -= 1
                if cursor.weekday() not in (3, 4):  # Thursday, Friday
                    batch.append(from_date(cursor))
            results = await asyncio.gather(*(self.api.prices_on_day(d) for d in batch), return_exceptions=True)
            for deven, rows in zip(batch, results, strict=True):
                if isinstance(rows, NotAvailable):
                    continue
                if isinstance(rows, Exception):
                    raise rows
                if sum(1 for r in rows if r.get("zTotTran")) >= 20 and len(found) < depth:
                    found.append((deven, rows))
        found.sort(key=lambda item: item[0], reverse=True)
        return found

    async def screener_reference(self, topic: str = "overview") -> dict:
        try:
            return screener.reference(topic)
        except screener.FilterError as exc:
            raise InputError(str(exc)) from exc

    async def screen_stocks(
        self,
        filter: str | None = None,  # noqa: A002 - public tool argument name
        preset: str | None = None,
        market: str | None = None,
        security_type: str | None = "سهام",
        industry: str | None = None,
        columns: list[str] | None = None,
        sort: str | None = None,
        descending: bool | None = None,
        limit: int = 30,
        include_untraded: bool = False,
        adjusted: bool = True,
    ) -> dict:
        started = time.monotonic()
        try:
            chosen = screener.preset(preset) if preset else None
            has_filter = bool(filter and filter.strip())
            if not has_filter and chosen is None:
                raise InputError('Give a filter (e.g. "volume > 2 * avg(volume, 20) and close_pct > 1"), a preset, or both. See screener_reference.')
            sources = ([chosen.filter] if chosen else []) + ([filter] if has_filter else [])
            conditions = [screener.compile_filter(text) for text in sources]
            custom_sort = bool(sort and sort.strip())
            sort_text = sort.strip() if custom_sort else (chosen.sort if chosen else "value")
            sort_key = screener.compile_expression(sort_text)
            if descending is None:
                descending = chosen.descending if chosen and not custom_sort else True
            labelled: list[tuple[str, screener.Compiled]] = []
            for spec in columns or []:
                body, label = spec.rsplit(" as ", 1) if " as " in spec else (spec, spec)
                labelled.append((label.strip() or body.strip(), screener.compile_expression(body)))
        except screener.FilterError as exc:
            raise InputError(str(exc)) from exc

        if not labelled:
            labelled = [(name, screener.compile_expression(name)) for name in ("symbol", "last", "close_pct", "volume", "value")]
            shown = {label for label, _ in labelled}
            order_of = [f.name for f in screener.FIELDS]
            for name in sorted({n for c in conditions for n in c.fields}, key=order_of.index):
                spec = next(f for f in screener.FIELDS if f.name == name)
                if name not in shown and spec.kind != "text" and len(labelled) < 12:
                    labelled.append((name, screener.compile_expression(name)))
                    shown.add(name)
            for condition in conditions:  # the aggregate/lagged terms of the filter, as evidence for each hit
                for text, fn in condition.evidence[:4]:
                    if text not in shown and len(labelled) < 16:
                        labelled.append((text, screener.Compiled(text, fn, "num", condition.lookback, False, frozenset())))
                        shown.add(text)
        elif labelled[0][0] != "symbol":
            labelled.insert(0, ("symbol", screener.compile_expression("symbol")))

        everything = [*conditions, sort_key, *(c for _, c in labelled)]
        depth = max(c.lookback for c in everything)
        need_flows = any(c.uses_flows for c in everything)

        (total, universe), overview = await asyncio.gather(
            self._watch_universe(market, security_type, industry, None, 0, not include_untraded),
            self.api.market_overview(1),
        )
        today = int(overview.get("marketActivityDEven") or from_date(tehran_now().date()))
        tables, flows = await asyncio.gather(
            self._trading_day_tables(today, depth) if depth else _just([]),
            self._client_flows_by_instrument(universe) if need_flows else _just({}),
        )

        wanted = {r["instrument_id"] for r in universe}
        per_day = [{r.get("instrumentID"): r for r in rows if r.get("instrumentID") in wanted} for _, rows in tables]
        by_instrument: dict[str, list[dict]] = {}
        for iid in wanted:
            # The end-of-day table lists only symbols that traded. A silent day after the symbol's first appearance
            # counts as zero volume; days before it first appeared stay unknown.
            sequence = [day.get(iid) for day in per_day]
            first_seen = max((i for i, raw in enumerate(sequence) if raw), default=-1)
            by_instrument[iid] = [
                screener.build_history_day(raw) if raw else (screener.NOT_TRADED if i < first_seen else screener.NO_DATA)
                for i, raw in enumerate(sequence)
            ]

        matched: list[screener.Ctx] = []
        for row in universe:
            today_values = screener.build_today(row, flows.get(row["instrument_id"]) if need_flows else None)
            days = by_instrument.get(row["instrument_id"], [])
            if adjusted and days:
                days = [dict(d) for d in days]
                screener.adjust_history(today_values.get("yesterday"), days)
            ctx = screener.Ctx(today_values, days)
            if all(screener.passes(c, ctx) for c in conditions):
                matched.append(ctx)

        keyed = []
        for ctx in matched:
            value = sort_key.fn(ctx, 0)
            keyed.append((None if value is None else (int(value) if isinstance(value, bool) else value), ctx))
        present_rows = [item for item in keyed if item[0] is not None]
        absent_rows = [item for item in keyed if item[0] is None]
        try:
            present_rows.sort(key=lambda item: item[0], reverse=bool(descending))
        except TypeError as exc:
            raise InputError("The sort expression must give numbers (or text) for every row.") from exc
        ordered = [ctx for _, ctx in present_rows + absent_rows]
        limit = _clamp(limit, 1, 300)
        out = [{label: screener.tidy(c.fn(ctx, 0)) for label, c in labelled} for ctx in ordered[:limit]]

        now = tehran_now()
        notes: list[str] = []
        if is_session_hours(now):
            notes.append("The session is still open: today's volume, value, trades and real/legal flows are partial, so ratios to past averages are understated.")
        if depth and len(tables) < depth:
            notes.append(f"Only {len(tables)} of the {depth} requested past trading days were available; rows lacking history do not match history conditions.")
        if need_flows:
            notes.append("real_* values come from the exchange's client-type table; *_value fields are estimated as net volume x vwap.")
        if not ordered:
            idle = None if include_untraded else await self._idle_note(
                "past-day fields (close[1], avg(volume, 20) ...) still work, and include_untraded=True keeps every symbol in the universe."
            )
            notes.append(idle or "No instrument matched. Loosen a threshold, or check field names with screener_reference.")
        return {
            "filter": " and ".join(f"({text.strip()})" for text in sources),
            "preset": chosen.name if chosen else None,
            "universe": {"instruments": len(universe), "of_total_in_watch": total, "market": market, "security_type": security_type, "industry": industry},
            "as_of": {"date": fmt_date(today), "jdate": jdate(today), "session_open": is_session_hours(now)},
            "history": {
                "trading_days_loaded": len(tables),
                "from": fmt_date(tables[-1][0]) if tables else None,
                "to": fmt_date(tables[0][0]) if tables else None,
                "adjusted_for_capital_changes": bool(adjusted and tables),
            },
            "matched": len(ordered),
            "returned": len(out),
            "sorted_by": sort_text,
            "descending": bool(descending),
            "rows": out,
            "units": "prices and values in rial, volumes in shares, percentages in percent",
            "notes": notes,
            "elapsed_seconds": round(time.monotonic() - started, 2),
        }

    async def industry_summary(self, market: str | None = None, limit: int = 15) -> dict:
        watch = await self.market_watch(market=market, security_type="سهام", only_traded=True, limit=700, detail="full")
        try:
            flows = await self._client_flows_by_instrument(watch["rows"])
        except (NotAvailable, UpstreamError):
            flows = {}
        groups: dict[str, list[dict]] = {}
        for r in watch["rows"]:
            groups.setdefault(r["industry"] or "?", []).append(r)
        out = []
        for name, rows in groups.items():
            cap = sum(r["market_cap"] or 0 for r in rows)
            weighted = (
                sum((r["last_pct"] or 0) * (r["market_cap"] or 0) for r in rows) / cap if cap else None
            )
            best = max(rows, key=lambda r: r["last_pct"] if r["last_pct"] is not None else -999)
            worst = min(rows, key=lambda r: r["last_pct"] if r["last_pct"] is not None else 999)
            out.append(
                {
                    "industry": name,
                    "symbols": len(rows),
                    "value": sum(r["value"] or 0 for r in rows),
                    "volume": sum(r["volume"] or 0 for r in rows),
                    "market_cap": cap,
                    "avg_change_pct": shape._r(sum(r["last_pct"] or 0 for r in rows) / len(rows)),
                    "cap_weighted_change_pct": shape._r(weighted),
                    "index_effect": shape._r(sum(r["effect_on_index"] or 0 for r in rows)),
                    "top_gainer": {"symbol": best["symbol"], "pct": best["last_pct"]},
                    "top_loser": {"symbol": worst["symbol"], "pct": worst["last_pct"]},
                    "real_net_value_estimated": _real_net_value(rows, flows) if flows else None,
                    "in_buy_queue": sum(1 for r in rows if r["buy_queue_probable"]),
                    "in_sell_queue": sum(1 for r in rows if r["sell_queue_probable"]),
                }
            )
        out.sort(key=lambda r: r["value"], reverse=True)
        return {"total_industries": len(out), "industries": out[: _clamp(limit, 1, 80)], "units": "rial"}

    async def index_contributors(self, limit: int = 15) -> dict:
        watch = await self.market_watch(security_type="سهام", only_traded=False, limit=700, detail="full")
        rows = [r for r in watch["rows"] if r["effect_on_index"] is not None]
        limit = _clamp(limit, 1, 60)
        pos = sorted(rows, key=lambda r: r["effect_on_index"], reverse=True)[:limit]
        neg = sorted(rows, key=lambda r: r["effect_on_index"])[:limit]
        cut = lambda r: {"symbol": r["symbol"], "effect_on_index": r["effect_on_index"], "last_pct": r["last_pct"], "industry": r["industry"]}  # noqa: E731
        return {"positive": [cut(r) for r in pos], "negative": [cut(r) for r in neg], "unit": "index points"}

    # ------------------------------------------------------------------ indices: history, members
    async def _resolve_index(self, index: str) -> dict:
        bourse, fara = await asyncio.gather(self.api.indices(1), self.api.indices(2))
        try:
            return indexmod.resolve_index(index, bourse, fara)
        except ValueError as exc:
            raise InputError(str(exc)) from exc

    async def index_history(
        self,
        index: str,
        from_date: str | None = None,
        to_date: str | None = None,
        limit: int = 120,
        intraday: bool = False,
        granularity: str = "auto",
    ) -> dict:
        entry = await self._resolve_index(index)
        try:
            if intraday:
                return indexmod.shape_index_intraday(await self.api.index_intraday(entry["ins_code"]), entry, limit=limit, today=_today_deven())
            rows = await self.api.index_history(entry["ins_code"])
            return indexmod.shape_index_history(rows, entry, from_date=from_date, to_date=to_date, limit=limit, granularity=granularity)
        except ValueError as exc:
            raise InputError(str(exc)) from exc

    async def _index_effects(self, entry: dict) -> tuple[list[dict] | None, str]:
        """Each stock's effect (index points) on the market's total index, with where it came from.

        The published table (Index/GetInstEffect) is used when it adds up to the total index's move; the exchange sometimes serves the
        previous session's table in the evening. Then, for the Bourse, the TSE gateway's live ``effectonIndex`` figures (the same numbers,
        already in the market rows) are tried. Otherwise the published table is returned anyway so the output can say why effects are withheld.
        """
        source = "Index/GetInstEffect"
        try:
            table: list[dict] | None = await self.api.index_effects(_today_deven(), entry["flow"])
        except (NotAvailable, UpstreamError):
            table = None
        if table and indexmod.effects_usable(table, entry):
            return table, source
        if entry["flow"] == 1:
            try:
                rows, _ = await self._market_rows()
            except (NotAvailable, UpstreamError):
                rows = []
            gateway = indexmod.effects_from_market_rows(rows, 1)
            if gateway and indexmod.effects_usable(gateway, entry):
                return gateway, "TSE gateway (effectonIndex)"
        return table, source

    async def index_constituents(self, index: str, sort_by: str = "effect", descending: bool = True, limit: int = 25) -> dict:
        entry = await self._resolve_index(index)
        members = await self.api.index_members(entry["ins_code"])
        effects, effects_source = await self._index_effects(entry)  # a bonus: without it the members still come back, effects null
        caps = None
        if str(sort_by).strip().casefold() in ("market_cap", "cap"):  # the member list has no share counts: take them from the market feed
            rows, _ = await self._market_rows()
            caps = {r["ins_code"]: r["market_cap"] for r in rows if r.get("market_cap") and r.get("ins_code")}
        try:
            return indexmod.shape_index_constituents(
                members, entry, effects=effects, sort_by=sort_by, descending=descending, limit=limit, market_caps=caps, effects_source=effects_source
            )
        except ValueError as exc:
            raise InputError(str(exc)) from exc

    # ------------------------------------------------------------------ fund registry
    async def fund_ranking(
        self,
        fund_type: str | None = None,
        sort_by: str = "return_1y",
        descending: bool = True,
        min_net_assets: float | None = None,
        limit: int = 25,
        detail: str = "compact",
    ) -> dict:
        try:
            ids = fundmod.resolve_fund_types(fund_type)
            fundmod.resolve_sort(sort_by)  # fail before fetching anything
        except ValueError as exc:
            raise InputError(str(exc)) from exc
        by_type: dict[int, list[dict]] = {}
        for start in range(0, len(ids), 4):  # a few at a time: 15 small requests for "all types"
            batch = ids[start : start + 4]
            for type_id, rows in zip(batch, await asyncio.gather(*(self.api.funds(i) for i in batch)), strict=True):
                by_type[type_id] = rows
        try:
            return fundmod.shape_fund_ranking(
                by_type, sort_by=sort_by, descending=descending, min_net_assets=min_net_assets, limit=limit, detail=detail
            )
        except ValueError as exc:
            raise InputError(str(exc)) from exc

    async def market_snapshot(self, date: str | int, sort_by: str = "value", limit: int = 30, security_type: str | None = "stock") -> dict:
        deven = _date_arg(date)
        if deven is None:
            raise InputError("date is required")
        _check_type(security_type)
        rows = await self.api.prices_on_day(deven)
        if not rows:
            return {"date": fmt_date(deven), "jdate": jdate(deven), "count": 0, "rows": [], "note": "No data (holiday or future date?)."}
        keymap = {"value": "qTotCap", "volume": "qTotTran5J", "trades": "zTotTran", "change_pct": "priceChange"}
        if sort_by not in keymap:
            raise InputError(f"sort_by must be one of {sorted(keymap)}")
        shaped = []
        for r in rows:
            close, y = shape._f(r.get("pClosing")), shape._f(r.get("priceYesterday"))
            shaped.append(
                {
                    "symbol": clean(r.get("lVal18AFC")),
                    "name": clean(r.get("lVal30")),
                    "close": close,
                    "last": shape._f(r.get("pDrCotVal")),
                    "yesterday": y,
                    "change_pct": shape.pct_change(close, y),
                    "open": shape._f(r.get("priceFirst")),
                    "high": shape._f(r.get("priceMax")),
                    "low": shape._f(r.get("priceMin")),
                    "volume": shape._i(r.get("qTotTran5J")),
                    "value": shape._i(r.get("qTotCap")),
                    "trades": shape._i(r.get("zTotTran")),
                    "instrument_id": r.get("instrumentID"),
                }
            )
        live_types: dict[str, str] = {}
        try:  # today's instruments carry their exact type (and TAL segments) in the live feed
            live_types = {r["instrument_id"]: r["security_type"] for r in (await self._market_rows())[0]}
        except (NotAvailable, UpstreamError):
            pass
        for r in shaped:
            r["type"] = live_types.get(r["instrument_id"]) or marketfeed.type_from_instrument_id(r["instrument_id"])
        shaped = [r for r in shaped if marketfeed.security_type_matches(r["type"], security_type)]
        shaped = [r for r in shaped if (r["trades"] or 0) > 0 and (r["yesterday"] or 0) > 1]  # a reference price of 1 is an unpriced contract
        key = "change_pct" if sort_by == "change_pct" else sort_by
        shaped.sort(key=lambda r: (r[key] is None, -(r[key] or 0)))
        return {
            "date": fmt_date(deven),
            "jdate": jdate(deven),
            "traded_instruments": len(shaped),
            "rows": shaped[: _clamp(limit, 1, 300)],
            "units": "rial",
        }

    async def market_holder_moves(self, limit: int = 30) -> dict:
        data = await self.api.holder_moves_market()
        dates = [fmt_date(d) for d in data.get("dates", [])]
        rows = []
        for holder in data.get("shareHoldersChanges", []):
            for item in holder.get("insList", []):
                days = [shape._f(item.get(k)) for k in ("firstDay", "secondDay", "thirdDay", "fourthDay", "fifthDay")]
                if None in days or days[0] == days[-1]:
                    continue
                rows.append(
                    {
                        "holder": clean(holder.get("name")),
                        "instrument": clean(item.get("name")),
                        "shares_first_day": int(days[0]),
                        "shares_last_day": int(days[-1]),
                        "change": int(days[-1] - days[0]),
                        "change_pct": shape.pct_change(days[-1], days[0]),
                    }
                )
        rows.sort(key=lambda r: abs(r["change_pct"] or 0), reverse=True)
        return {"dates": dates, "moves": rows[: _clamp(limit, 1, 200)], "total_moves": len(rows),
                "note": "Large holders whose position in an instrument changed over the last 5 reported days."}

    # ------------------------------------------------------------------ symbol level
    async def search_symbol(self, query: str, limit: int = 15) -> dict:
        rows = await self.api.search(ascii_digits(clean(query) or query))
        out = []
        if not rows:  # the search never returns closing-price-only (TAL) symbols such as خساپا3; the market feed does
            for r in (await self.resolver.feed_symbols(match_key(query), exact=False))[: _clamp(limit, 1, 50)]:
                out.append(
                    {
                        "symbol": clean(r.get("lva")),
                        "name": clean(r.get("lvc")),
                        "ins_code": str(r.get("insCode")),
                        "market": FLOW_NAMES.get(int(r.get("flow") or 0), str(r.get("flow"))),
                        "board": marketfeed.BOARD_TITLES.get((r.get("cGrValCot") or "").strip()) or clean(r.get("cGrValCot")),
                    }
                )
        for r in rows[: _clamp(limit, 1, 50)]:
            out.append(
                {
                    "symbol": clean(r.get("lVal18AFC")),
                    "name": clean(r.get("lVal30")),
                    "ins_code": str(r.get("insCode")),
                    "market": FLOW_NAMES.get(int(r.get("flow") or 0), str(r.get("flow"))),
                    "board": clean(r.get("cgrValCotTitle")) or clean(r.get("cgrValCot")),
                }
            )
        return {"query": query, "count": len(out), "results": out}

    async def quote(self, symbol: str) -> dict:
        inst = await self._inst(symbol)
        info, closing = await asyncio.gather(self.api.instrument_info(inst.ins_code), self.api.closing_info(inst.ins_code))
        return {"instrument": inst.brief(), **shape.shape_quote(closing, info)}

    async def order_book(self, symbol: str) -> dict:
        inst = await self._inst(symbol)
        info, rows, closing = await asyncio.gather(
            self.api.instrument_info(inst.ins_code), self.api.best_limits(inst.ins_code), self.api.closing_info(inst.ins_code)
        )
        thr = info.get("staticThreshold") or {}
        book = shape.shape_order_book(rows, shape._f(thr.get("psGelStaMax")), shape._f(thr.get("psGelStaMin")))
        return {
            "instrument": inst.brief(),
            "as_of": {"date": fmt_date(closing.get("dEven")), "last_trade_time": fmt_time(closing.get("hEven"))},
            **book,
        }

    async def order_book_history(
        self,
        symbol: str,
        date: str | None = None,
        from_time: str | None = None,
        to_time: str | None = None,
        step_seconds: int = 300,
    ) -> dict:
        inst = await self._inst(symbol)
        deven = _date_arg(date) or await self._latest_deven(inst.ins_code)
        rows = await self.api.best_limits_history(inst.ins_code, deven)
        if not rows:
            return {"instrument": inst.brief(), "date": fmt_date(deven), "snapshots_in_range": 0, "note": "No order-book events (holiday, suspended, or not traded)."}
        upper, lower = await self._limits(inst.ins_code, deven)
        snaps = shape.reconstruct_book(rows)
        start = _time_arg(from_time) if from_time else SESSION_WINDOW[0]
        end = _time_arg(to_time) if to_time else SESSION_WINDOW[1]
        timeline = shape.book_timeline(
            snaps, upper, lower, start=start, end=end, step_seconds=_clamp(step_seconds, 5, 3600)
        )
        first_event, last_event = snaps[0]["time"], snaps[-1]["time"]
        complete = last_event >= 122500
        return {
            "instrument": inst.brief(),
            "date": fmt_date(deven),
            "jdate": jdate(deven),
            "total_events": len(snaps),
            "events_span": {"first": fmt_time(first_event), "last": fmt_time(last_event), "covers_full_session": complete},
            "warning": None
            if complete
            else "TSETMC's order-book history for this day ends before the close. For the current trading day it "
            "is typically published only partially until the next trading day; use order_book for the live book.",
            "price_limits": {"upper": upper, "lower": lower},
            "window": {"from": fmt_time(start), "to": fmt_time(end)},
            **timeline,
            "note": "Snapshots are rebuilt from TSETMC's delta feed by carrying unchanged levels forward. "
            "The default window covers pre-open and the session (08:30-12:35); pass from_time/to_time "
            "('00:00', '23:59') to include the out-of-session order entry that TSETMC also records.",
        }

    async def _ticks(self, ins: str, date: str | None) -> tuple[int, list[dict]]:
        deven = _date_arg(date)
        latest = await self._latest_deven(ins)
        if deven is None or deven == latest:
            return latest, await self.api.trades_latest(ins)
        return deven, await self.api.trades_history(ins, deven)

    async def trades(
        self,
        symbol: str,
        date: str | None = None,
        from_time: str | None = None,
        to_time: str | None = None,
        min_volume: int = 0,
        limit: int = 200,
        newest_first: bool = False,
    ) -> dict:
        inst = await self._inst(symbol)
        deven, raw = await self._ticks(inst.ins_code, date)
        ticks = shape.shape_ticks(raw)
        start, end = _time_arg(from_time), _time_arg(to_time)
        if start or end:
            ticks = [t for t in ticks if (start is None or _hms(t["time"]) >= start) and (end is None or _hms(t["time"]) <= end)]
        if min_volume:
            ticks = [t for t in ticks if t["volume"] >= min_volume]
        matched = len(ticks)
        if newest_first:
            ticks.reverse()
        limit = _clamp(limit, 1, MAX_ROWS)
        return {
            "instrument": inst.brief(),
            "date": fmt_date(deven),
            "jdate": jdate(deven),
            "matched": matched,
            "returned": min(matched, limit),
            "truncated": matched > limit,
            "trades": ticks[:limit],
            "units": "price/value in rial, volume in shares",
        }

    async def trade_summary(
        self,
        symbol: str,
        date: str | None = None,
        from_time: str | None = None,
        to_time: str | None = None,
        interval_minutes: int = 5,
    ) -> dict:
        inst = await self._inst(symbol)
        deven, raw = await self._ticks(inst.ins_code, date)
        start, end = _time_arg(from_time), _time_arg(to_time)
        if start or end:
            raw = [r for r in raw if (start is None or (r.get("hEven") or 0) >= start) and (end is None or (r.get("hEven") or 0) <= end)]
        official = None if (start or end) else await self._official_day(inst.ins_code, deven)
        result = shape.aggregate_ticks(
            raw,
            interval_minutes=_clamp(interval_minutes, 1, 60),
            official_volume=shape._f(official.get("qTotTran5J")) if official else None,
            official_count=shape._f(official.get("zTotTran")) if official else None,
        )
        return {"instrument": inst.brief(), "date": fmt_date(deven), "jdate": jdate(deven), **result}

    async def price_history(
        self,
        symbol: str,
        from_date: str | None = None,
        to_date: str | None = None,
        limit: int = 250,
        adjusted: bool = False,
        granularity: str = "daily",
    ) -> dict:
        inst = await self._inst(symbol)
        raw = await self.api.daily_prices(inst.ins_code)
        series, events = shape.shape_daily_prices(raw, adjusted=adjusted)
        start, end = _date_arg(from_date), _date_arg(to_date)
        if start:
            series = [r for r in series if int(r["date"].replace("-", "")) >= start]
        if end:
            series = [r for r in series if int(r["date"].replace("-", "")) <= end]
        try:
            series = shape.aggregate_prices(series, granularity)
        except ValueError as exc:
            raise InputError(str(exc)) from exc
        total = len(series)
        series = series[-_clamp(limit, 1, MAX_ROWS):]
        if events and series:  # only events after the first returned row change the values shown
            first_day = series[0].get("date") or series[0]["from"]  # aggregated bars carry from/to instead of one date
            events = [e for e in events if e["date"] > first_day]
        return {
            "instrument": inst.brief(),
            "adjusted": adjusted,
            "adjustment_events": events if adjusted else None,
            "total_in_range": total,
            "returned": len(series),
            "rows": series,
            "units": "rial",
            "note": "Rows are ascending by date; 'close' is the exchange closing (weighted) price, 'last' the last trade."
            + (" Prices are back-adjusted for capital increases and dividends." if adjusted else ""),
        }

    async def technical_indicators(self, symbol: str, days: int = 5, adjusted: bool = True) -> dict:
        inst = await self._inst(symbol)
        raw = await self.api.daily_prices(inst.ins_code)
        series, events = shape.shape_daily_prices(raw, adjusted=adjusted)
        # silent days (no trade) carry yesterday's price and no high/low: they take part in the adjustment chain above,
        # but not in the indicators
        traded = [r for r in series if (r["trades"] or 0) > 0 and r["high"] and r["low"] and r["close"]]
        if len(traded) < technical.MIN_SESSIONS:
            raise InputError(f"{inst.symbol} has {len(traded)} traded session(s): too few for indicators.")
        result = technical.compute(traded, _clamp(days, 0, TECHNICAL_MAX_DAYS))
        latest_day = traded[-1]
        year_ago = (dt.date.fromisoformat(latest_day["date"]) - dt.timedelta(days=365)).isoformat()
        notes = [
            "Computed by this server from the exchange's daily prices; the exchange does not publish these indicators.",
            "Prices are back-adjusted for capital increases and dividends (adjusted=false uses raw prices); volumes are not adjusted."
            if adjusted
            else "Prices are raw (not adjusted): a capital increase or dividend shows as a price gap and distorts the indicators.",
            "Only sessions in which the symbol traded are used; 'close' is the exchange's closing price (قیمت پایانی).",
        ]
        now = tehran_now()
        if is_session_hours(now) and latest_day["date"] < now.date().isoformat():
            notes.append("Today's session is still open: it is not in the daily series until the close.")
        notes.append("Information, not investment advice.")
        return {
            "instrument": inst.brief(),
            "as_of": {"date": latest_day["date"], "jdate": latest_day["jdate"]},
            "adjusted": adjusted,
            "sessions_used": len(traded),
            "price": {k: latest_day[k] for k in ("close", "last", "open", "high", "low", "change_pct", "volume", "value")},
            **result,
            "adjustment_events_last_year": [e for e in events if e["date"] > year_ago] if adjusted else None,
            "units": "prices in rial (adjusted when adjusted=true), volumes in shares, *_pct in percent",
            "note": " ".join(notes),
        }

    async def real_legal_flow(self, symbol: str, days: int = 10) -> dict:
        inst = await self._inst(symbol)
        days = _clamp(days, 0, 90)
        current, closing = await asyncio.gather(self.api.client_type(inst.ins_code), self.api.closing_info(inst.ins_code))
        volume, value = shape._f(closing.get("qTotTran5J")), shape._f(closing.get("qTotCap"))
        vwap = shape._safe_div(value, volume)
        out: dict[str, Any] = {
            "instrument": inst.brief(),
            "latest_session": {"date": fmt_date(closing.get("dEven")), **shape.shape_client_type(current, vwap=vwap)},
        }
        if days:
            rows = await self._client_type_rows(inst.ins_code, days)
            series = shape.shape_client_type_history(rows)
            net = [s["real_net_value"] for s in series if s["real_net_value"] is not None]
            out["history"] = series
            out["history_summary"] = {
                "days": len(series),
                "real_net_value_total": sum(net) if net else None,
                "days_with_real_inflow": sum(1 for n in net if n > 0),
                "days_with_real_outflow": sum(1 for n in net if n < 0),
            }
        out["units"] = (
            "value in rial, volume in shares. history rows are published by the exchange; latest_session values are estimated "
            "(net volume x VWAP) because the live table has volumes and counts only"
        )
        return out

    async def _client_type_rows(self, ins: str, days: int) -> list[dict]:
        """The newest ``days`` trading days of real/legal figures: one call for the whole history, per-day calls as a fallback."""
        try:
            everything = await self.api.client_type_history_all(ins)
        except (NotAvailable, UpstreamError):
            everything = []
        traded = [r for r in everything if any((r.get(k) or 0) > 0 for k in ("buy_I_Volume", "buy_N_Volume", "sell_I_Volume", "sell_N_Volume"))]
        if traded:
            return sorted(traded, key=lambda r: r.get("recDate") or 0, reverse=True)[:days]
        daily = await self.api.daily_prices(ins)
        dates = [int(r["dEven"]) for r in sorted(daily, key=lambda r: r["dEven"], reverse=True) if (r.get("zTotTran") or 0) > 0][: days + 2]
        results = await asyncio.gather(*(self.api.client_type_history(ins, d) for d in dates), return_exceptions=True)
        # today's history is not always published yet: ask for two extra dates and keep the newest `days` that exist
        return [dict(r, recDate=r.get("recDate") or d) for d, r in zip(dates, results, strict=True) if isinstance(r, dict) and r][:days]

    async def shareholders(self, symbol: str) -> dict:
        inst = await self._inst(symbol)
        info, rows = await asyncio.gather(self.api.instrument_info(inst.ins_code), self.api.shareholders_last(inst.ins_code))
        holders = shape.shape_holders(rows)
        shares_out = shape._f(info.get("zTitad"))
        listed_pct = sum(h["percent"] or 0 for h in holders)
        return {
            "instrument": inst.brief(),
            "shares_outstanding": shape._i(shares_out),
            "listed_holders": len(holders),
            "listed_percent_total": shape._r(listed_pct),
            "other_holders_percent": shape._r(100 - listed_pct),
            "top5_percent": shape._r(sum(h["percent"] or 0 for h in holders[:5])),
            "holders": holders,
            "note": "TSETMC lists holders above ~1% (major shareholders / سهامداران عمده). holder_id (valid for this snapshot) can be passed to shareholder_portfolio.",
        }

    async def _holder_series(self, inst: Instrument, holder: str, days: int) -> dict:
        """One major holder's position over time, reduced to the days on which it changed."""
        current = await self.api.shareholders_last(inst.ins_code)
        key = match_key(holder)
        found = [r for r in current if key == match_key(r.get("shareHolderShareID")) or key in match_key(r.get("shareHolderName"))]
        names = "; ".join(clean(r.get("shareHolderName")) or "?" for r in sorted(current, key=lambda r: -(r.get("perOfShares") or 0))[:8])
        if not found:
            raise InputError(f"No major holder of {inst.symbol} matches '{holder}'. Current holders: {names}")
        if len(found) > 1:
            raise InputError(f"'{holder}' matches {len(found)} holders of {inst.symbol}; be more specific: " + "; ".join(clean(r.get("shareHolderName")) or "?" for r in found[:6]))
        pick = found[0]
        rows = await self.api.holder_history(inst.ins_code, pick["shareHolderShareID"], _clamp(days, 5, 500))
        series = sorted((r for r in rows if r.get("dEven")), key=lambda r: r["dEven"])
        changes: list[dict] = []
        previous: float | None = None
        for r in series:
            shares = shape._f(r.get("numberOfShares"))
            if shares is not None and shares != previous:
                changes.append(
                    {
                        "date": fmt_date(r["dEven"]),
                        "jdate": jdate(r["dEven"]),
                        "shares": int(shares),
                        "percent": shape._f(r.get("perOfShares")),
                        "shares_change": None if previous is None else int(shares - previous),
                    }
                )
            previous = shares if shares is not None else previous
        first, last = (series[0], series[-1]) if series else ({}, {})
        net = shape._f(last.get("numberOfShares")) is not None and shape._f(first.get("numberOfShares")) is not None
        return {
            "instrument": inst.brief(),
            "holder": clean(pick.get("shareHolderName")),
            "holder_id": pick.get("shareHolderShareID"),
            "period": {"from": fmt_date(first["dEven"]) if first else None, "to": fmt_date(last["dEven"]) if last else None, "days_read": len(series)},
            "net_change_shares": int(shape._f(last["numberOfShares"]) - shape._f(first["numberOfShares"])) if net else None,
            "net_change_percent_points": shape._r((shape._f(last.get("perOfShares")) or 0) - (shape._f(first.get("perOfShares")) or 0), 3) if net else None,
            "changes": changes,
            "note": "Daily position of this holder; only days on which the number of shares changed are listed (the first row is the starting position).",
        }

    async def shareholder_history(self, symbol: str, date: str | None = None, holder: str | None = None, days: int = 250) -> dict:
        inst = await self._inst(symbol)
        if holder:
            return await self._holder_series(inst, holder, days)
        deven = _date_arg(date) or await self._latest_deven(inst.ins_code)
        rows = await self.api.shareholder_snapshots(inst.ins_code, deven)
        return {"instrument": inst.brief(), "snapshots": shape.shape_holder_snapshots(rows)}

    async def shareholder_portfolio(self, holder_id: int | str) -> dict:
        rows = await self.api.holder_portfolio(holder_id)
        holdings = []
        for r in rows:
            instrument = r.get("instrument") or {}
            holdings.append(
                {
                    "symbol": clean(instrument.get("lVal18AFC")),
                    "name": clean(instrument.get("lVal30")),
                    "shares": shape._i(r.get("numberOfShares")),
                    "percent": shape._f(r.get("perOfShares")),
                    "change_amount": shape._f(r.get("changeAmount")),
                }
            )
        holdings.sort(key=lambda h: h["percent"] or 0, reverse=True)
        return {"holder_id": holder_id, "holdings": holdings}

    async def corporate_actions(self, symbol: str) -> dict:
        inst = await self._inst(symbol)
        adjustments, capital = await asyncio.gather(self.api.price_adjustments(inst.ins_code), self.api.share_changes(inst.ins_code))
        adj = []
        for r in sorted(adjustments, key=lambda r: r.get("dEven") or 0, reverse=True):
            before, after = shape._f(r.get("pClosingNotAdjusted")), shape._f(r.get("pClosing"))
            adj.append(
                {
                    "date": fmt_date(r.get("dEven")),
                    "jdate": jdate(r.get("dEven")),
                    "price_before": before,
                    "price_after": after,
                    "factor": shape._r(shape._safe_div(after, before), 6),
                }
            )
        cap = []
        for r in sorted(capital, key=lambda r: r.get("dEven") or 0, reverse=True):
            old, new = shape._f(r.get("numberOfShareOld")), shape._f(r.get("numberOfShareNew"))
            cap.append(
                {
                    "date": fmt_date(r.get("dEven")),
                    "jdate": jdate(r.get("dEven")),
                    "shares_before": shape._i(old),
                    "shares_after": shape._i(new),
                    "increase_pct": shape.pct_change(new, old),
                }
            )
        return {"instrument": inst.brief(), "price_adjustments": adj, "capital_changes": cap}

    async def symbol_statistics(self, symbol: str) -> dict:
        inst = await self._inst(symbol)
        rows = await self.api.statistics(inst.ins_code)
        return {"instrument": inst.brief(), "metrics": shape.shape_statistics(rows)}

    async def supervisor_messages(self, symbol: str | None = None, limit: int = 10, full_text: bool = False, market: str = "bourse") -> dict:
        limit = _clamp(limit, 1, 100)
        if symbol:
            inst = await self._inst(symbol)
            rows = await self.api.messages_for(inst.ins_code)
            label: Any = inst.brief()
        else:
            # the exchange lists a few pinned old notices first, so asking for exactly `limit` rows loses recent ones
            rows = await self.api.messages_flow(_flow(market), min(max(limit * 3, 30), 200))
            label = {"market": market}
        rows = sorted(rows, key=lambda r: (r.get("dEven") or 0, r.get("hEven") or 0), reverse=True)[:limit]
        return {"scope": label, "messages": [shape.shape_message(r, full_text=full_text) for r in rows]}

    async def etf_nav(self, symbol: str) -> dict:
        inst = await self._inst(symbol)
        try:
            etf, closing = await asyncio.gather(self.api.etf(inst.ins_code), self.api.closing_info(inst.ins_code))
        except NotAvailable:
            return {"instrument": inst.brief(), "available": False, "note": "Not a fund/ETF unit, so no NAV data."}
        last = shape._f(closing.get("pDrCotVal"))
        redemption, issue = shape._f(etf.get("pRedTran")), shape._f(etf.get("pSubTran"))
        return {
            "instrument": inst.brief(),
            "available": True,
            "date": fmt_date(etf.get("deven")),
            "time": fmt_time(etf.get("hEven")),
            "last_price": last,
            "nav_redemption": redemption,
            "nav_issue": issue,
            "premium_to_redemption_nav_pct": shape.pct_change(last, redemption),
            "premium_to_issue_nav_pct": shape.pct_change(last, issue),
            "note": "pRedTran / pSubTran are the exchange's redemption (ابطال) and issue (صدور) NAV figures.",
        }

    # ------------------------------------------------------------------ Codal
    # ------------------------------------------------------------------ official lists, calendar, trading status
    async def top_lists(self, list_name: str | None = "catalogue", flow: int | str | None = None, limit: int = 20) -> dict:
        try:
            if toplists.is_catalogue(list_name):
                return toplists.catalogue(flow)
            request = toplists.resolve_top_list(str(list_name), flow, limit)
        except ValueError as exc:
            raise InputError(str(exc)) from exc
        family = request.definition.family
        try:
            if family == toplists.FAMILY_SECTORS:
                rows = await self.api.sector_top(request.top)
            else:
                fetch = {toplists.FAMILY_TRADE: self.api.trade_top, toplists.FAMILY_LIMITS: self.api.best_limits_top, toplists.FAMILY_CAP: self.api.market_cap_top}[family]
                rows = await fetch(request.site_type, request.flow, request.top)
        except NotAvailable as exc:  # the exchange answers HTTP 500 for a list it does not serve
            raise InputError(f"The exchange does not serve '{request.definition.name}' for flow {request.flow} right now (HTTP 500). Call top_lists with list_name='catalogue' for the others.") from exc
        return toplists.shape_top_list(request, rows)

    async def capital_calendar(
        self, flow: int | str | None = 1, direction: str = "upcoming", days: int = 30, limit: int = 50, kind: str = "all", today: str | None = None
    ) -> dict:
        try:
            flows = calendar_events.parse_flows(flow)
            calendar_events.check_arguments(direction, kind, days, limit)
        except ValueError as exc:
            raise InputError(str(exc)) from exc
        top = calendar_events.adjustment_fetch_size(days)
        wants_adjustments = calendar_events.sources_needed(kind, direction)[1]
        shares = await asyncio.gather(*(self.api.share_changes_by_flow(f) for f in flows))
        adjustments = await asyncio.gather(*(self.api.price_adjust_by_flow(f, top) for f in flows)) if wants_adjustments else None
        try:
            return calendar_events.capital_calendar(
                dict(zip(flows, shares, strict=True)), dict(zip(flows, adjustments, strict=True)) if adjustments else None,
                flow=flow, direction=direction, days=days, limit=limit, kind=kind, today=today, adjustments_top=top if adjustments else None,
            )
        except ValueError as exc:  # an unreadable `today`
            raise InputError(str(exc)) from exc

    async def trading_status(self, kind: str = "suspended", market: str | None = None, symbol: str | None = None, limit: int = 50) -> dict:
        try:
            plan = status.plan_trading_status(kind, market, symbol, limit)
        except ValueError as exc:
            raise InputError(str(exc)) from exc
        if plan.kind in ("suspended", "supervision"):
            fetched = await asyncio.gather(*(self.api.supervision_list(s, t) for s, t in plan.supervision_lists))
            return status.shape_supervision(dict(zip(plan.supervision_lists, fetched, strict=True)), kind=plan.kind, symbol=plan.symbol, limit=plan.limit)
        if plan.kind == "state_changes":
            return status.shape_state_changes(await self.api.state_log(plan.state_top or 200), limit=plan.limit)
        inst = await self._inst(plan.symbol or "")
        history, record = await asyncio.gather(self.api.state_history(inst.ins_code), self.api.supervision_for(inst.ins_code))
        return status.shape_symbol_history(history, instrument=inst.brief(), supervision=record, limit=plan.limit)

    # ------------------------------------------------------------------ derivatives (options, futures)
    async def option_chain(
        self,
        underlying: str | None = None,
        expiry: str | None = None,
        market: str | None = None,
        option_type: str | None = None,
        moneyness: str | None = None,
        min_volume: float = 0,
        min_open_interest: float = 0,
        strike_window_pct: float | None = None,
        sort_by: str | None = None,
        limit: int | None = None,
        include_greeks: bool = False,
        risk_free_rate: float = 0.30,
    ) -> dict:
        try:
            flow = derivatives.option_flow(market)
        except ValueError as exc:
            raise InputError(str(exc)) from exc
        rows = await self.api.option_market_watch(flow)
        try:
            return derivatives.option_chain(
                rows, underlying, expiry, market=market, option_type=option_type, moneyness=moneyness, min_volume=min_volume,
                min_open_interest=min_open_interest, strike_window_pct=strike_window_pct, sort_by=sort_by, limit=limit,
                include_greeks=include_greeks, risk_free_rate=risk_free_rate,
            )
        except ValueError as exc:
            raise InputError(str(exc)) from exc

    async def option_strategy(
        self,
        underlying: str,
        strategy: str = "covered_call",
        expiry: str | None = None,
        contracts: int = 1,
        lower_strike: float | None = None,
        upper_strike: float | None = None,
        strike: float | None = None,
        legs: list[dict] | None = None,
        spot_price: float | None = None,
        market: str | None = None,
    ) -> dict:
        try:
            flow = derivatives.option_flow(market)
        except ValueError as exc:
            raise InputError(str(exc)) from exc
        rows = await self.api.option_market_watch(flow)
        try:
            return derivatives.option_strategy(
                rows, underlying, strategy=strategy, expiry=expiry, contracts=contracts,
                lower_strike=lower_strike, upper_strike=upper_strike, strike=strike,
                legs=legs, spot_price=spot_price, market=market,
            )
        except ValueError as exc:
            raise InputError(str(exc)) from exc

    async def option_arbitrage(
        self,
        underlying: str | None = None,
        max_days: int = 35,
        min_yield_pct: float = 30.0,
        risk_free_rate: float = 0.30,
        min_volume: int = 0,
        market: str | None = None,
    ) -> dict:
        try:
            flow = derivatives.option_flow(market)
        except ValueError as exc:
            raise InputError(str(exc)) from exc
        rows = await self.api.option_market_watch(flow)
        try:
            return derivatives.option_arbitrage(
                rows, max_days=max_days, min_yield_pct=min_yield_pct,
                risk_free_rate=risk_free_rate, min_volume=min_volume,
                underlying=underlying, market=market,
            )
        except ValueError as exc:
            raise InputError(str(exc)) from exc

    async def futures_market(
        self, underlying: str | None = None, sort_by: str | None = None, limit: int | None = None, descending: bool | None = None
    ) -> dict:
        rows = await self.api.future_market_watch()
        try:
            return derivatives.futures_market(rows, underlying, sort_by=sort_by, descending=descending, limit=limit)
        except ValueError as exc:
            raise InputError(str(exc)) from exc

    # ------------------------------------------------------------------ commodity and energy exchanges
    async def commodity_market(
        self,
        view: str = "trades",
        date: str | None = None,
        to_date: str | None = None,
        group: str | None = None,
        product: str | None = None,
        traded_only: bool = True,
        sort_by: str | None = None,
        limit: int | None = None,
    ) -> dict:
        """IME physical market. Upstream: ``ime_daily`` (latest-session lookup, only without a date), then ``ime_trades`` for the trades view or
        ``ime_rings`` + ``ime_markets`` + ``ime_daily`` + ``ime_usd_rate`` for the summary view."""
        try:
            request = commodity.plan(view, date, to_date, group, product, traded_only, sort_by, limit)
        except ValueError as exc:  # DateError is one
            raise InputError(str(exc)) from exc
        resolved = request.start is None
        recent: list[dict] = []
        if resolved:
            first, last = commodity.recent_window(tehran_now().date())
            recent = await self.api.ime_daily(first, last)
            day = commodity.latest_session(recent)
            if day is None:
                raise InputError("IME published no physical-market session in the last two weeks. Pass date (Gregorian 2026-11-04 or Jalali 1405/08/13) for an older day.")
            start = end = day
        else:
            start, end = request.start or 0, request.end or request.start or 0
        if request.view == "trades":
            rows = await self.api.ime_trades(jdate(start) or "", jdate(end) or "", request.main_cat)
            return commodity.shape_trades(rows, request, start, end, resolved=resolved)
        rings = await self.api.ime_rings(jdate(start) or "", jdate(end) or "")
        markets = await self.api.ime_markets(jdate(start) or "", jdate(end) or "")
        if resolved:
            daily = commodity.daily_upto(recent, end)
        else:
            first, last = commodity.chart_window(end) if start == end else (jdate(start) or "", jdate(end) or "")
            daily = await self.api.ime_daily(first, last)
        try:
            usd = await self.api.ime_usd_rate()
        except UpstreamError:  # a nicety: the summary stands without it
            usd = []
        return commodity.shape_summary(rings, markets, daily, usd, start, end, resolved=resolved)

    async def energy_market(
        self,
        view: str = "trades",
        market: str | None = None,
        date: str | None = None,
        to_date: str | None = None,
        product: str | None = None,
        auction_id: int | None = None,
        traded_only: bool = True,
        sort_by: str | None = None,
        limit: int | None = None,
    ) -> dict:
        """Iran Energy Exchange. Upstream, one host (``webapi.iee.ir``): trades -> ``iee_physical_trades`` / ``iee_power_trades`` (one call each, the
        latest-session lookup reuses the same call over a week); offers -> ``iee_physical_offers`` / ``iee_power_offers``; auction -> ``iee_auction`` +
        ``iee_auction_trades``; overview -> ``iee_markets_today`` + ``iee_physical_glance`` + ``iee_power_glance``."""
        try:
            request = energy.plan(view, market, date, to_date, product, auction_id, traded_only, sort_by, limit)
        except ValueError as exc:
            raise InputError(str(exc)) from exc
        if request.view == "trades":
            return await self._energy_trades(request)
        if request.view == "offers":
            raw: dict[str, list[dict]] = {}
            more: list[str] = []
            fetchers = {"physical": self.api.iee_physical_offers, "power": self.api.iee_power_offers}
            for market_name in request.markets:  # one after the other: the exchange is slow and shared
                envelope = await fetchers[market_name]()
                raw[market_name] = envelope.get("results") or []
                if ((envelope.get("pagedMetaData") or [{}])[0]).get("hasNext") and not any(energy.is_held(r) for r in raw[market_name]):
                    more.append(market_name)  # a page of nothing but upcoming auctions: there may be more behind it
            return energy.shape_offers(raw, request, more=more)
        if request.view == "auction":
            auction_id_ = request.auction_id or 0
            try:
                envelope = await self.api.iee_auction(auction_id_)
            except NotAvailable as exc:  # unknown ids answer HTTP 400
                raise InputError(f"The exchange has no auction {auction_id_}. Take auction_id from a row of view='trades' or view='offers'.") from exc
            results = envelope.get("results") or []
            if not results:
                raise InputError(f"The exchange has no auction {auction_id_}. Take auction_id from a row of view='trades' or view='offers'.")
            trades = (await self.api.iee_auction_trades(auction_id_)).get("results") or []
            return energy.shape_auction(results[0], trades)
        today = await self.api.iee_markets_today()
        physical = await self.api.iee_physical_glance()
        power = await self.api.iee_power_glance()
        return energy.shape_overview(today.get("results") or [], physical.get("results") or [], power.get("results") or [])

    async def _energy_trades(self, request: energy.EnergyRequest) -> dict:
        fetchers = {"physical": self.api.iee_physical_trades, "power": self.api.iee_power_trades}
        resolved = request.start is None
        if resolved:
            first, last = energy.recent_window(tehran_now().date())
        else:
            first, last = jdate(request.start) or "", jdate(request.end or request.start) or ""
        raw: dict[str, list[dict]] = {}
        truncated: list[str] = []
        for market_name in request.markets:
            envelope = await fetchers[market_name](first, last)
            raw[market_name] = envelope.get("results") or []
            if ((envelope.get("pagedMetaData") or [{}])[0]).get("hasNext"):
                truncated.append(market_name)
        if resolved:
            start = end = energy.latest_day(row for rows in raw.values() for row in rows) or from_date(tehran_now().date())
        else:
            start, end = request.start or 0, request.end or request.start or 0
        return energy.shape_trades(raw, request, start, end, resolved=resolved, truncated=truncated)

    async def codal_filings(
        self,
        symbol: str | None = None,
        from_date: str | None = None,
        to_date: str | None = None,
        title_contains: str | None = None,
        category: int = -1,
        letter_type: int = -1,
        limit: int = 20,
        page: int = 1,
    ) -> dict:
        params: dict[str, Any] = {"Category": category, "LetterType": letter_type, "PageNumber": max(1, page)}
        if symbol:
            inst = await self._inst(symbol)
            params["Symbol"] = inst.symbol
        for key, value in (("FromDate", from_date), ("ToDate", to_date)):
            deven = _date_arg(value)
            if deven:
                jy, jm, jd = _jalali(deven)
                params[key] = f"{jy:04d}/{jm:02d}/{jd:02d}"
        wanted = _clamp(limit, 1, 100)
        needle = match_key(title_contains) if title_contains else None
        letters: list[dict] = []
        scanned = pages_read = 0
        current, total_pages, total = params["PageNumber"], None, None
        while True:  # a title filter is applied here, so keep reading pages until enough titles match
            params["PageNumber"] = current
            data = await self.api.codal_search(**params)
            total, total_pages = data.get("Total"), data.get("Page")
            page_letters = [shape.shape_codal_letter(r, CODAL_SITE) for r in data.get("Letters", [])]
            scanned += len(page_letters)
            pages_read += 1
            letters += [r for r in page_letters if needle is None or needle in match_key(r["title"])]
            exhausted = not page_letters or bool(total_pages and current >= total_pages)
            if needle is None or len(letters) >= wanted or exhausted or pages_read >= CODAL_SCAN_PAGES:
                break
            current += 1
        out: dict[str, Any] = {
            "total_matches": total if needle is None else None,
            "total_before_title_filter": total if needle else None,
            "pages": total_pages,
            "page": params["PageNumber"] if needle is None else current - pages_read + 1,
            "returned": len(letters[:wanted]),
            "filings": letters[:wanted],
            "note": "published/sent are Jalali timestamps as shown on Codal. Pass 'page' to read older filings.",
        }
        if needle:
            out["title_filter"] = {"scanned_filings": scanned, "scanned_pages": pages_read, "next_page": None if exhausted else current + 1}
        return {k: v for k, v in out.items() if v is not None}

    async def codal_company(self, symbol: str) -> dict:
        inst = await self._inst(symbol)
        data = await self.api.codal_publisher(inst.symbol)
        if not data:
            return {"instrument": inst.brief(), "available": False}
        return {
            "instrument": inst.brief(),
            "available": True,
            "name": clean(data.get("name")),
            "isic": data.get("isic"),
            "ceo": clean(data.get("executiveManager")),
            "address": clean(data.get("address")),
            "phone": data.get("telNo"),
            "fax": data.get("faxNo"),
            "activity": clean(data.get("activitySubject")),
        }

    # ------------------------------------------------------------------ Codal letter contents
    async def _codal_row(self, tracing_no: int) -> dict:
        data = await self.api.codal_search(TracingNo=int(tracing_no))
        for row in data.get("Letters") or []:
            if row.get("TracingNo") == int(tracing_no):
                return row
        raise InputError(f"No Codal letter has tracing number {tracing_no}. Find one with codal_filings.")

    async def codal_letter(self, tracing_no: int, sheet: int | None = None) -> dict:
        row = await self._codal_row(tracing_no)
        out: dict[str, Any] = shape.shape_codal_letter(row, CODAL_SITE)
        url = row.get("Url") or ""
        if not (row.get("HasHtml") and "Decision.aspx" in url):
            out["note"] = "This letter has no readable page on Codal; use its PDF or Excel link."
            return out
        html = await self.api.codal_page(url, sheet)
        ds = cr.datasource(html)
        if ds is None:
            out["text"], truncated = cr.visible_text(html)
            if truncated:
                out["truncated"] = True
            return out
        out["report"] = cr.meta(ds)
        out["sheets"] = cr.sheets(html)
        out["sheet"] = cr.selected_sheet(html) if sheet is None else sheet
        out["unit_note"] = cr.label(html, "ctl00_pPriceNote")
        capital = cr.number(cr.label(html, "ctl00_lblListedCapital"))
        if capital is not None:
            out["listed_capital_million_rial"] = capital
        tables = cr.grids(ds)
        for t in tables:
            if len(t["rows"]) > MAX_TABLE_ROWS:
                t["rows"], t["rows_cut"] = t["rows"][:MAX_TABLE_ROWS], len(t["rows"])
        out["tables"] = tables
        if ds.get("type") == CODAL_MONTHLY:
            summary = cr.monthly(ds)
            out["monthly_summary"] = {k: v for k, v in summary.items() if k not in ("tables",) and k not in out["report"]}
        elif ds.get("type") == CODAL_STATEMENTS and tables:
            name = next((o["name"] for o in out["sheets"] if o["sheet"] == out["sheet"]), "")
            kind = next((k for k in ("income", "balance", "cashflow") if cr.pick_sheet([{"sheet": 0, "name": name}], k) == 0), None)
            if kind:
                out["key_items"] = cr.statement(tables[0], kind, out["report"].get("fiscal_year_end"))
        if out["sheets"] and len(out["sheets"]) > 1:
            out["note"] = "This page shows one sheet; call again with sheet=<id from sheets> for another (balance sheet, cash flow, notes...)."
        return out

    async def _codal_letters(self, symbol: str, letter_type: int, *, length: int | None = None, pages: int = 1) -> tuple[Instrument, list[dict]]:
        """Letters of one company and type, newest period first; amended or audited re-issues replace earlier ones."""
        inst = await self._inst(symbol)
        rows: list[dict] = []
        for page in range(1, pages + 1):
            params: dict[str, Any] = {"Symbol": inst.symbol, "LetterType": letter_type, "PageNumber": page}
            if length:
                params["Length"] = length
            data = await self.api.codal_search(**params)
            letters = data.get("Letters") or []
            rows += [r for r in letters if clean(r.get("Symbol")) == inst.symbol and r.get("HasHtml") and "Decision.aspx" in (r.get("Url") or "") and not r.get("IsEstimate")]
            if len(letters) < 20 or len(rows) >= 40:
                break
        # the search also lists the reports of subsidiaries filed under the parent's symbol: their titles end with
        # «(شرکت ...)» (and their report template says «زیرمجموعه», checked after reading). Keep the company's own reports.
        def own(r: dict) -> bool:
            return not re.search(r"\(شرکت[^)]*\)\s*$", cr.tidy(r.get("Title") or ""))
        return inst, [r for r in rows if own(r)]

    @staticmethod
    def _period_of(title: str) -> tuple[str | None, int | None, bool]:
        t = cr.tidy(title)
        end = re.search(r"منتهی به\s*(\d{4}/\d{2}/\d{2})", t)
        months = re.search(r"(\d+)\s*ماهه", t)
        n = 12 if "سال مالی" in t and not months else (int(months[1]) if months else None)
        return (end[1] if end else None), n, "تلفیقی" in t

    def _latest_per_period(self, rows: list[dict], consolidated: bool | None = None) -> list[dict]:
        best: dict[tuple, dict] = {}
        for r in rows:
            end, months, cons = self._period_of(r.get("Title") or "")
            if end is None or (consolidated is not None and cons != consolidated):
                continue
            k = (end, months, cons)
            audited = "حسابرسی شده" in cr.tidy(r.get("Title") or "")
            rank = (audited, r.get("PublishDateTime") or "")
            if k not in best or rank > best[k]["_rank"]:
                best[k] = {**r, "_rank": rank, "_end": end, "_months": months, "_consolidated": cons}
        return sorted(best.values(), key=lambda r: (r["_end"], r["_months"] or 0, r["_rank"]), reverse=True)

    async def _statement_set(self, row: dict, kinds: tuple[str, ...]) -> dict:
        first = await self.api.codal_page(row["Url"])
        options = cr.sheets(first)
        if not options:
            raise UpstreamError(f"Codal letter {row.get('TracingNo')} has no structured statements")
        shown = cr.selected_sheet(first)
        out: dict[str, Any] = {"letter": shape.shape_codal_letter(row, CODAL_SITE), "report": None}
        for kind in kinds:
            sid = cr.pick_sheet(options, kind)
            if sid is None:
                out[kind] = {"available": False}
                continue
            html = first if sid == shown else await self.api.codal_page(row["Url"], sid)
            ds = cr.datasource(html)
            if ds and out["report"] is None:
                out["report"] = cr.meta(ds)
            tables = cr.grids(ds) if ds else []
            fy_end = (out["report"] or {}).get("fiscal_year_end")
            out[kind] = cr.statement(tables[0], kind, fy_end) if tables else {"available": False}
        if out["report"] is None:
            raise UpstreamError(f"Codal letter {row.get('TracingNo')} has no structured statements")
        return out

    async def _fill_last_year(self, symbol: str, latest: dict, consolidated: bool) -> None:
        """Interim reports of some templates (banks) leave the last-full-year column empty or 0; take it from that year's annual report."""
        items = (latest.get("income") or {}).get("items") or {}
        if not any(c in items and not items[c].get("last_year") for c in ("revenue", "net_profit")):
            return
        col = ((latest.get("income") or {}).get("columns") or {}).get("last_year") or ""
        found = re.search(r"\d{4}/\d{2}/\d{2}", col)
        try:
            _, rows = await self._codal_letters(symbol, CODAL_STATEMENTS, length=12)
            annual = [r for r in self._latest_per_period(rows, consolidated) if r["_months"] == 12]
            if found:
                annual = [r for r in annual if r["_end"] == found[0]] or annual
            for r in annual[:2]:
                st = await self._statement_set(r, ("income",))
                if "زیرمجموعه" in (st["report"].get("report") or ""):
                    continue
                year = (st.get("income") or {}).get("items") or {}
                for concept, vals in items.items():
                    full = (year.get(concept) or {}).get("current")
                    if full is not None and not vals.get("last_year"):
                        vals["last_year"] = full
                latest["income"]["last_year_from"] = {"tracing_no": st["letter"]["tracing_no"], "period_end": st["report"].get("period_end")}
                return
        except (UpstreamError, InputError):
            return

    async def financial_statements(self, symbol: str, period: str = "latest", consolidated: bool = False, history: int = 1) -> dict:
        if period not in ("latest", "annual"):
            raise InputError("period must be 'latest' (newest report, interim or annual) or 'annual' (newest full fiscal year)")
        inst, rows = await self._codal_letters(symbol, CODAL_STATEMENTS, length=12 if period == "annual" else None)
        letters = self._latest_per_period(rows, consolidated)
        if not letters:
            return {"instrument": inst.brief(), "available": False, "note": "No structured financial statements of this company on Codal (investment funds file NAV reports instead: see etf_nav and fund_ranking; other letters are in codal_filings)."}
        history = _clamp(history, 1, 6)
        latest = None
        while letters:
            candidate = await self._statement_set(letters[0], ("income", "balance", "cashflow"))
            if "زیرمجموعه" in (candidate["report"].get("report") or ""):  # a subsidiary's report under the parent's symbol
                letters = letters[1:]
                continue
            latest = candidate
            break
        if latest is None:
            return {"instrument": inst.brief(), "available": False, "note": "Only subsidiaries' statements were found under this symbol on Codal."}
        months = latest["report"].get("period_months")
        if (months or 12) < 12:
            await self._fill_last_year(symbol, latest, consolidated)
        latest["ratios"] = cr.ratios(latest["income"], latest["balance"], latest["cashflow"], months)
        out: dict[str, Any] = {"instrument": inst.brief(), "latest": latest}
        if history > 1:
            series = []
            for r in letters[1:history]:
                try:
                    st = await self._statement_set(r, ("income",))
                except (UpstreamError, InputError):
                    continue
                items = st["income"].get("items", {}) if isinstance(st.get("income"), dict) else {}
                series.append({"period_end": st["report"].get("period_end"), "period_months": st["report"].get("period_months"), "tracing_no": st["letter"]["tracing_no"],
                               **{k: (items.get(k) or {}).get("current") for k in ("revenue", "gross_profit", "operating_profit", "net_profit", "eps")}})
            out["earlier_periods"] = series
        out["units"] = "statement amounts in million rial (see unit); per-share figures in rial"
        out["note"] = (
            "Read from the company's own Codal statements. 'previous' is the same period last year, 'last_year' the last full fiscal year "
            "(restated where the company restated it). revenue_ttm/net_profit_ttm are computed here: last full year + this period - the same period last year."
        )
        return out

    async def monthly_activity(self, symbol: str, months: int = 3, products: bool = True) -> dict:
        inst, rows = await self._codal_letters(symbol, CODAL_MONTHLY, pages=2 if months > 8 else 1)
        letters = self._latest_per_period(rows)
        if not letters:
            return {"instrument": inst.brief(), "available": False, "note": "No monthly activity reports (ن-۳۰) of this company on Codal."}
        months = _clamp(months, 1, 12)
        reports = []
        for i, r in enumerate(letters[:months]):
            html = await self.api.codal_page(r["Url"])
            ds = cr.datasource(html)
            if ds is None:
                continue
            m = cr.monthly(ds)
            if "زیرمجموعه" in (m.get("report") or ""):
                continue
            m["tracing_no"] = r.get("TracingNo")
            m["page"] = shape.shape_codal_letter(r, CODAL_SITE)["links"]["page"]
            if not products or i > 0:
                m.pop("products", None)
                m.pop("tables", None)
            reports.append(m)
        for a, b in zip(reports, reports[1:], strict=False):
            if a.get("month_sales") and b.get("month_sales"):
                a["month_change_pct"] = round((a["month_sales"] - b["month_sales"]) / abs(b["month_sales"]) * 100, 1)
        return {
            "instrument": inst.brief(),
            "reports": reports,
            "units": "sales amounts in million rial, rates in rial, quantities in the unit shown",
            "note": "From the company's monthly activity reports on Codal (amended reports replace the originals). Products are listed for the newest month.",
        }

    async def fundamentals(self, symbol: str) -> dict:
        inst = await self._inst(symbol)
        # Codal's search answers HTTP 429 to bursts, so its two lookups run one after the other (the quote is TSETMC, in parallel)
        async def codal() -> tuple[Any, Any]:
            try:
                fs_: Any = await self.financial_statements(symbol)
            except (UpstreamError, InputError) as e:
                fs_ = e
            try:
                ma_: Any = await self.monthly_activity(symbol, months=3, products=False)
            except (UpstreamError, InputError) as e:
                ma_ = e
            return fs_, ma_

        quote, both = await asyncio.gather(self.quote(symbol), codal(), return_exceptions=True)
        fs, ma = both if isinstance(both, tuple) else (both, both)
        out: dict[str, Any] = {"instrument": inst.brief()}
        price = shares = mcap = None
        if isinstance(quote, dict):
            price = (quote.get("close") or {}).get("price") or (quote.get("last") or {}).get("price")
            f = quote.get("fundamentals") or {}
            shares = f.get("shares_outstanding")
            mcap = int(price * shares) if price and shares else f.get("market_cap")  # one price for market cap and every ratio
            out["market"] = {"price": price, "date": quote.get("jdate"), "shares_outstanding": shares, "market_cap": mcap,
                             "exchange_eps": f.get("eps"), "exchange_pe": f.get("pe"), "sector_pe": f.get("sector_pe")}
        if isinstance(fs, dict) and fs.get("latest"):
            lt = fs["latest"]
            mult = cr.unit_multiplier((lt.get("income") or {}).get("unit"))
            r = lt.get("ratios") or {}
            inc = (lt.get("income") or {}).get("items", {})
            bal = (lt.get("balance") or {}).get("items", {})
            out["latest_statement"] = {"period_end": lt["report"].get("period_end"), "period_months": lt["report"].get("period_months"),
                                       "audited": lt["report"].get("audited"), "tracing_no": lt["letter"]["tracing_no"],
                                       **{k: (inc.get(k) or {}).get("current") for k in ("revenue", "net_profit", "eps")},
                                       "equity": (bal.get("equity") or {}).get("current"), "unit": "million rial (eps in rial)"}
            out["profitability"] = {k: r[k] for k in ("gross_margin_pct", "operating_margin_pct", "net_margin_pct", "roe_ttm_pct", "roa_ttm_pct", "revenue_growth_pct", "net_profit_growth_pct", "loss_ratio_pct") if k in r}
            out["balance_sheet"] = {k: r[k] for k in ("current_ratio", "debt_ratio_pct", "liabilities_to_equity", "financial_debt_to_equity", "free_cash_flow", "loans_to_deposits_pct", "equity_to_assets_pct") if k in r}
            val: dict[str, Any] = {}
            ni_ttm, rev_ttm = r.get("net_profit_ttm"), r.get("revenue_ttm")
            equity = (bal.get("equity") or {}).get("current")
            if ni_ttm is not None and shares:
                val["eps_ttm_estimated"] = round(ni_ttm * mult / shares, 1)
                if price and val["eps_ttm_estimated"] > 0:
                    val["pe_ttm_estimated"] = round(price / val["eps_ttm_estimated"], 2)
            if mcap and rev_ttm:
                val["ps_ttm_estimated"] = round(mcap / (rev_ttm * mult), 2)
            if mcap and equity:
                val["pb_estimated"] = round(mcap / (equity * mult), 2)
            if val:
                val["note"] = "Computed here from the price and the company's latest Codal statements (trailing twelve months); not published by the exchange."
                out["valuation"] = val
        elif isinstance(fs, dict):
            out["latest_statement"] = {"available": False, "note": fs.get("note")}
        if isinstance(ma, dict) and ma.get("reports"):
            out["monthly_sales"] = [{k: m.get(k) for k in ("month_end", "month_sales", "month_change_pct", "ytd_sales", "ytd_growth_pct") if m.get(k) is not None} for m in ma["reports"]]
        errors = {n: str(e) for n, e in (("quote", quote), ("financial_statements", fs), ("monthly_activity", ma)) if isinstance(e, Exception)}
        if errors:
            out["unavailable"] = errors
        out["units"] = "price and market cap in rial; statement amounts in million rial; sales in million rial"
        return out

    # ------------------------------------------------------------------ everything about one symbol
    async def symbol_overview(self, symbol: str) -> dict:
        inst = await self._inst(symbol)
        ins = inst.ins_code

        missing: list[str] = []

        async def safe(name: str, coro: Any) -> Any:
            """Optional sections must not sink the whole dossier; say which ones are missing instead."""
            try:
                return await asyncio.wait_for(coro, timeout=SECTION_TIMEOUT)
            except (UpstreamError, asyncio.TimeoutError):
                missing.append(name)
                return None

        info, identity, closing, book, client, holders, filings, messages = await asyncio.gather(
            self.api.instrument_info(ins),
            safe("identity", self.api.identity(ins)),
            self.api.closing_info(ins),
            safe("order_book", self.api.best_limits(ins)),
            safe("real_legal", self.api.client_type(ins)),
            safe("major_shareholders", self.api.shareholders_last(ins)),
            safe("recent_filings", self.api.codal_search(Symbol=inst.symbol, PageNumber=1)),
            safe("recent_supervisor_messages", self.api.messages_for(ins)),
        )
        quote = shape.shape_quote(closing, info)
        thr = info.get("staticThreshold") or {}
        out: dict[str, Any] = {
            "identity": shape.shape_identity(info, identity),
            "quote": quote,
            "order_book": shape.shape_order_book(book or [], shape._f(thr.get("psGelStaMax")), shape._f(thr.get("psGelStaMin"))),
        }
        if client:
            out["real_legal"] = shape.shape_client_type(client, vwap=quote["vwap"])
        if holders:
            top = shape.shape_holders(holders)
            out["major_shareholders"] = {"top5_percent": shape._r(sum(h["percent"] or 0 for h in top[:5])), "top": top[:5]}
        if filings:
            out["recent_filings"] = [shape.shape_codal_letter(r, CODAL_SITE) for r in filings.get("Letters", [])[:5]]
        if messages:
            recent = sorted(messages, key=lambda r: (r.get("dEven") or 0, r.get("hEven") or 0), reverse=True)[:3]
            out["recent_supervisor_messages"] = [shape.shape_message(r, limit=240) for r in recent]
        if missing:
            out["unavailable_sections"] = sorted(set(missing))
        return out


# ---------------------------------------------------------------------- module helpers
def _is_fara(row: dict) -> bool:
    """Fara Bourse? Rows of the exchange feed say so; gateway rows name their market."""
    return bool(row["fara"] if "fara" in row else "فرابورس" in (row.get("market") or ""))


def _real_net_value(rows: list[dict], flows: dict[str, dict]) -> int:
    """Estimated real-person net inflow of a group of symbols: net real volume x each symbol's vwap, rial."""
    total = 0.0
    for r in rows:
        f = flows.get(r["instrument_id"])
        if f:
            net = (shape._f(f.get("buy_I_Volume")) or 0) - (shape._f(f.get("sell_I_Volume")) or 0)
            total += net * (r["vwap"] or r["last"] or 0)
    return int(total)


async def _just(value: Any) -> Any:
    return value


def _hms(text: str | None) -> int:
    return int(ascii_digits((text or "00:00:00").replace(":", "")))


def _jalali(deven: int) -> tuple[int, int, int]:
    from .dates import gregorian_to_jalali

    d = to_date(deven)
    return gregorian_to_jalali(d.year, d.month, d.day)


_COMPACT = (
    "symbol", "name", "last", "last_pct", "close", "close_pct", "volume", "value", "trades",
    "pe", "market_cap", "at_upper_limit", "at_lower_limit", "industry",
)


def _compact_watch(row: dict, extra: tuple[str, ...] = ()) -> dict:
    out = {k: row.get(k) for k in _COMPACT}
    for key in extra:
        if key in row:
            out[key] = row[key]
    return out


def utc_now() -> dt.datetime:  # pragma: no cover - tiny wrapper for easy patching
    return dt.datetime.now(dt.timezone.utc)
