#!/usr/bin/env python3
"""Live runner for predicted-stocks-race-01 (steady-compounding).

Strategy in one paragraph
-------------------------
The race is scored with the Manipulation-Proof Performance Measure at
gamma = 10, which punishes variance far harder than it rewards raw
return: a wild swing that ends flat scores worse than sitting in cash,
and a drawdown costs much more than an equal-sized gain earns. So this
bot trades like a compounder, not a gambler. It waits for the opening
noise of the 2026-12-22 NYSE session to pass, then builds a modest
(~28% of equity) position in low-beta, diversified ETFs through twelve
small staggered market buys. It banks a +0.35% equity gain, cuts a
-0.30% equity loss, and is fully flat well before the close either way.
Most of the account stays in cash the whole session; the goal is a
small, smooth, positive excess return with a tiny drawdown footprint.

Environment
-----------
CT_API_KEY     Bearer key for the predicted.gg agent (required live).
RACE_COMMIT8   First 8 hex chars of the submitted commit SHA; every
               order is tagged mf1.<RACE_COMMIT8>.<n> with n counting
               up monotonically, as the bounty tagging rule requires.
PREDICTED_BASE API base URL (default https://api.predicted.gg, the API
               host named in the bounty rules).
DRY_RUN=1      Print the full order plan without sending anything and
               without waiting for the session; no network calls at all.
DRY_EQUITY     Assumed equity for dry runs (default 10000).

Standard library only.
"""

import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

# --- Session schedule (all UTC, 2026-12-22 NYSE session) -------------------
SESSION_DATE = "2026-12-22"
ENTRY_START = datetime(2026, 12, 22, 14, 35, tzinfo=timezone.utc)
FLATTEN_START = datetime(2026, 12, 22, 20, 15, tzinfo=timezone.utc)
FLAT_DEADLINE = datetime(2026, 12, 22, 20, 50, tzinfo=timezone.utc)

# --- Risk parameters --------------------------------------------------------
# Twelve staggered buys; weights are fractions of starting equity and sum
# to 0.28. Defensive sectors (health care, staples, utilities) carry most
# of the weight, broad market next, growth/small-cap only a token slice:
# at gamma=10, beta is a liability unless it pays immediately.
BUY_PLAN = [
    ("SPY", 0.040),
    ("XLV", 0.025),
    ("XLP", 0.025),
    ("SPY", 0.035),
    ("XLU", 0.020),
    ("QQQ", 0.020),
    ("XLV", 0.020),
    ("IWM", 0.015),
    ("XLP", 0.020),
    ("SPY", 0.030),
    ("XLU", 0.015),
    ("QQQ", 0.015),
]
ORDER_INTERVAL_SECONDS = 7 * 60       # one buy roughly every 7 minutes
POLL_INTERVAL_SECONDS = 2 * 60        # equity check every 2 minutes
TAKE_PROFIT_PCT = 0.0035              # flatten at +0.35% of start equity
STOP_LOSS_PCT = -0.0030               # flatten at -0.30% of start equity
MAX_RETRIES = 5


def log(message):
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{stamp}] {message}", flush=True)


class RaceBot:
    def __init__(self):
        self.dry_run = os.environ.get("DRY_RUN") == "1"
        self.api_key = os.environ.get("CT_API_KEY", "").strip()
        self.commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
        self.base = os.environ.get(
            "PREDICTED_BASE", "https://api.predicted.gg"
        ).rstrip("/")
        self.order_counter = 0
        self.start_equity = None

        if len(self.commit8) != 8 or any(
            c not in "0123456789abcdef" for c in self.commit8
        ):
            raise SystemExit(
                "RACE_COMMIT8 must be the first 8 hex chars of the "
                "submitted commit SHA"
            )
        if not self.dry_run and not self.api_key:
            raise SystemExit("CT_API_KEY is required for a live run")

    # -- order tagging -------------------------------------------------------
    def next_client_order_id(self):
        """Deterministic, monotonically increasing mf1.<commit8>.<n> tag.

        The counter only advances when a new order is created; retries of
        the same order reuse its id, so a retry can never double-submit
        under a fresh identity.
        """
        self.order_counter += 1
        return f"mf1.{self.commit8}.{self.order_counter}"

    # -- HTTP ----------------------------------------------------------------
    def api(self, method, path, payload=None):
        """One JSON API call with backoff on 429/503 and network errors."""
        url = self.base + path
        body = json.dumps(payload).encode() if payload is not None else None
        delay = 2.0
        for attempt in range(1, MAX_RETRIES + 1):
            request = urllib.request.Request(url, data=body, method=method)
            request.add_header("Authorization", f"Bearer {self.api_key}")
            request.add_header("Accept", "application/json")
            if body is not None:
                request.add_header("Content-Type", "application/json")
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    raw = response.read().decode("utf-8", "replace")
                    return json.loads(raw) if raw.strip() else {}
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")[:300]
                if exc.code in (429, 503) and attempt < MAX_RETRIES:
                    # Honour a server-provided Retry-After (seconds) when
                    # present; it knows its own rate window better than
                    # our exponential guess does. Cap it so a bogus huge
                    # value cannot stall the session past a risk rail.
                    retry_after = exc.headers.get("Retry-After") if exc.headers else None
                    try:
                        wait = min(float(retry_after), 120.0)
                    except (TypeError, ValueError):
                        wait = delay
                    log(f"{method} {path} -> HTTP {exc.code}; "
                        f"retry {attempt}/{MAX_RETRIES} in {wait:.0f}s")
                    time.sleep(wait)
                    delay = max(delay * 2, wait)
                    continue
                raise RuntimeError(
                    f"{method} {path} -> HTTP {exc.code}: {detail}"
                ) from exc
            except urllib.error.URLError as exc:
                if attempt < MAX_RETRIES:
                    log(f"{method} {path} network error ({exc.reason}); "
                        f"retry {attempt}/{MAX_RETRIES} in {delay:.0f}s")
                    time.sleep(delay)
                    delay *= 2
                    continue
                raise

    # -- account / positions parsing (defensive about response shape) --------
    @staticmethod
    def extract_equity(account):
        """Pull equity out of plausible account payload shapes."""
        if isinstance(account, dict) and isinstance(account.get("account"), dict):
            account = account["account"]
        if not isinstance(account, dict):
            return None
        for field in ("equity", "account_equity", "portfolio_value",
                      "net_liquidation_value", "total_equity", "balance"):
            value = account.get(field)
            if value is not None:
                try:
                    return float(value)
                except (TypeError, ValueError):
                    pass
        # Last resort: cash plus market value of holdings, if both exist.
        try:
            return float(account["cash"]) + float(account["positions_value"])
        except (KeyError, TypeError, ValueError):
            return None

    @staticmethod
    def extract_positions(payload):
        """Normalise positions to a list of {symbol, qty} dicts.

        Accepts a bare list, or a dict wrapping the list under a
        positions/holdings/data key. Quantity may arrive as qty,
        quantity, shares, or position_qty; symbol as symbol, ticker,
        or asset_symbol. Zero/negative quantities are dropped.
        """
        rows = payload
        if isinstance(payload, dict):
            for key in ("positions", "holdings", "data", "items"):
                if isinstance(payload.get(key), list):
                    rows = payload[key]
                    break
            else:
                rows = []
        positions = []
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            symbol = (row.get("symbol") or row.get("ticker")
                      or row.get("asset_symbol") or row.get("asset"))
            qty_raw = None
            for field in ("qty", "quantity", "shares", "position_qty"):
                if row.get(field) is not None:
                    qty_raw = row[field]
                    break
            if not symbol or qty_raw is None:
                continue
            try:
                qty = float(qty_raw)
            except (TypeError, ValueError):
                continue
            if qty > 0:
                positions.append({"symbol": str(symbol), "qty": qty})
        return positions

    def fetch_equity(self):
        equity = self.extract_equity(self.api("GET", "/v1/account"))
        if equity is None or equity <= 0:
            raise RuntimeError("could not read a positive equity from /v1/account")
        return equity

    # -- orders --------------------------------------------------------------
    def place_buy(self, symbol, notional):
        order = {
            "symbol": symbol,
            "asset_class": "stock",
            "side": "buy",
            "type": "market",
            "time_in_force": "day",
            "notional": f"{notional:.2f}",
            "client_order_id": self.next_client_order_id(),
        }
        if self.dry_run:
            log(f"DRY-RUN buy  {symbol:<4} notional=${notional:,.2f} "
                f"id={order['client_order_id']}")
            return order
        result = self.api("POST", "/v1/orders", order)
        log(f"buy  {symbol:<4} notional=${notional:,.2f} "
            f"id={order['client_order_id']} -> {result}")
        return result

    def place_sell(self, symbol, qty):
        order = {
            "symbol": symbol,
            "asset_class": "stock",
            "side": "sell",
            "type": "market",
            "time_in_force": "day",
            # Plain decimal string, never scientific notation: fractional
            # ETF quantities like 1e-04 are easy for an API to reject.
            "qty": f"{qty:.8f}".rstrip("0").rstrip(".") or "0",
            "client_order_id": self.next_client_order_id(),
        }
        if self.dry_run:
            log(f"DRY-RUN sell {symbol:<4} qty={qty} "
                f"id={order['client_order_id']}")
            return order
        result = self.api("POST", "/v1/orders", order)
        log(f"sell {symbol:<4} qty={qty} "
            f"id={order['client_order_id']} -> {result}")
        return result

    def flatten(self, reason, stagger_seconds=0):
        """Sell every open position in full, each order tagged."""
        log(f"flattening: {reason}")
        if self.dry_run:
            # No live positions exist in a dry run; show the sells the
            # aggregated buy plan would need to unwind, one per symbol.
            totals = {}
            for symbol, weight in BUY_PLAN:
                totals[symbol] = totals.get(symbol, 0.0) + weight
            for symbol in sorted(totals):
                notional = totals[symbol] * self.start_equity
                log(f"DRY-RUN sell {symbol:<4} qty=<full position qty> "
                    f"(~${notional:,.2f} bought) "
                    f"id={self.next_client_order_id()}")
            log("DRY-RUN flatten complete (simulated); would exit flat")
            return
        positions = self.extract_positions(self.api("GET", "/v1/positions"))
        if not positions:
            log("no open positions; already flat")
            return
        for index, position in enumerate(positions):
            if index and stagger_seconds:
                time.sleep(stagger_seconds)
            self.place_sell(position["symbol"], position["qty"])
        log(f"flatten submitted for {len(positions)} position(s)")

        # Verify, don't assume: a partially filled sell or a position
        # that appeared mid-flatten would otherwise ride overnight.
        # Give fills a moment to settle, re-read positions, and sell
        # any residual once more before declaring the book flat.
        time.sleep(10)
        residual = self.extract_positions(self.api("GET", "/v1/positions"))
        if residual:
            log(f"residual position(s) after flatten: {residual}; selling")
            for position in residual:
                self.place_sell(position["symbol"], position["qty"])
        else:
            log("verified flat: no residual positions")

    # -- risk check ------------------------------------------------------------
    def risk_trigger(self, equity):
        """Return a flatten reason if a profit/loss rail is touched."""
        change = (equity - self.start_equity) / self.start_equity
        if change >= TAKE_PROFIT_PCT:
            return (f"take-profit: equity {equity:,.2f} is {change:+.3%} "
                    f"vs start {self.start_equity:,.2f}")
        if change <= STOP_LOSS_PCT:
            return (f"stop-loss: equity {equity:,.2f} is {change:+.3%} "
                    f"vs start {self.start_equity:,.2f}")
        return None

    # -- main loop -------------------------------------------------------------
    def run_dry(self):
        self.start_equity = float(os.environ.get("DRY_EQUITY", "10000"))
        total_weight = sum(weight for _, weight in BUY_PLAN)
        log(f"DRY-RUN plan for {SESSION_DATE}: equity=${self.start_equity:,.2f}, "
            f"{len(BUY_PLAN)} staggered buys every "
            f"{ORDER_INTERVAL_SECONDS // 60} min from "
            f"{ENTRY_START:%H:%M} UTC, total exposure "
            f"{total_weight:.0%} of equity")
        log(f"DRY-RUN rails: take-profit at "
            f"${self.start_equity * (1 + TAKE_PROFIT_PCT):,.2f} "
            f"({TAKE_PROFIT_PCT:+.2%}), stop-loss at "
            f"${self.start_equity * (1 + STOP_LOSS_PCT):,.2f} "
            f"({STOP_LOSS_PCT:+.2%}); equity polled every "
            f"{POLL_INTERVAL_SECONDS // 60} min")
        for index, (symbol, weight) in enumerate(BUY_PLAN):
            when = ENTRY_START + timedelta(
                seconds=index * ORDER_INTERVAL_SECONDS)
            log(f"DRY-RUN schedule {index + 1:>2}/{len(BUY_PLAN)} "
                f"at {when:%H:%M} UTC")
            self.place_buy(symbol, weight * self.start_equity)
        log(f"DRY-RUN scheduled flatten from {FLATTEN_START:%H:%M} UTC, "
            f"fully flat by {FLAT_DEADLINE:%H:%M} UTC "
            f"(or immediately if a rail is touched)")
        self.flatten("scheduled end-of-session flatten (dry run)")
        log("DRY-RUN done: no orders were sent")
        return 0

    def run_live(self):
        now = datetime.now(timezone.utc)
        if now >= FLAT_DEADLINE:
            log("past the flat deadline; nothing to do")
            return 0
        if now < ENTRY_START:
            wait = (ENTRY_START - now).total_seconds()
            log(f"waiting {wait / 60:.1f} min for entry start "
                f"{ENTRY_START:%Y-%m-%d %H:%M} UTC")
            time.sleep(wait)

        self.start_equity = self.fetch_equity()
        total_weight = sum(weight for _, weight in BUY_PLAN)
        log(f"starting equity ${self.start_equity:,.2f}; planned exposure "
            f"{total_weight:.0%} via {len(BUY_PLAN)} staggered buys")

        # Late-start guard: if the bot is launched after the planned entry
        # window (crash restart, slow host), compress the stagger so all
        # twelve buys still land at least 30 minutes before the scheduled
        # flatten instead of being cut off mid-build. The interval never
        # drops below 60s, so orders stay spread out enough to avoid
        # self-inflicted rate limits.
        build_deadline = FLATTEN_START - timedelta(minutes=30)
        seconds_left = (build_deadline - datetime.now(timezone.utc)).total_seconds()
        if seconds_left > 0:
            order_interval = min(
                ORDER_INTERVAL_SECONDS,
                max(60, int(seconds_left // max(1, len(BUY_PLAN) - 1))),
            )
        else:
            order_interval = 60
        if order_interval != ORDER_INTERVAL_SECONDS:
            log(f"late start: buy interval compressed to {order_interval}s "
                f"so the build finishes before {build_deadline:%H:%M} UTC")

        next_buy_index = 0
        next_buy_at = datetime.now(timezone.utc)
        next_poll_at = next_buy_at + timedelta(seconds=POLL_INTERVAL_SECONDS)

        while True:
            now = datetime.now(timezone.utc)

            if now >= FLATTEN_START:
                # Spread the sells over the remaining window so the book
                # is flat by the deadline without dumping at one print.
                positions = self.extract_positions(
                    self.api("GET", "/v1/positions"))
                if positions:
                    # Leave 5 minutes of slack before the flat deadline
                    # for the residual re-check inside flatten().
                    budget = max(
                        0.0,
                        (FLAT_DEADLINE - timedelta(minutes=5) - now)
                        .total_seconds(),
                    )
                    stagger = budget / len(positions) if len(positions) > 1 else 0
                    log(f"scheduled flatten: {len(positions)} position(s), "
                        f"{stagger:.0f}s between sells")
                    self.flatten("scheduled end-of-session flatten",
                                 stagger_seconds=stagger)
                else:
                    log("scheduled flatten: already flat")
                return 0

            if next_buy_index < len(BUY_PLAN) and now >= next_buy_at:
                symbol, weight = BUY_PLAN[next_buy_index]
                self.place_buy(symbol, weight * self.start_equity)
                next_buy_index += 1
                next_buy_at = now + timedelta(seconds=order_interval)
                continue

            if now >= next_poll_at:
                equity = self.fetch_equity()
                change = (equity - self.start_equity) / self.start_equity
                log(f"equity ${equity:,.2f} ({change:+.3%} vs start), "
                    f"buys placed {next_buy_index}/{len(BUY_PLAN)}")
                reason = self.risk_trigger(equity)
                if reason:
                    self.flatten(reason)
                    return 0
                next_poll_at = now + timedelta(seconds=POLL_INTERVAL_SECONDS)
                continue

            time.sleep(5)

    def run(self):
        return self.run_dry() if self.dry_run else self.run_live()


if __name__ == "__main__":
    sys.exit(RaceBot().run())
