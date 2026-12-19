from __future__ import annotations

import argparse
import os
import sys
import time
import traceback
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from dotenv import load_dotenv

from delta_client import DeltaClient
from state_store import JsonStateStore
from storage import CsvTradeStorage
from utils import (
    IST,
    expiry_dt_for_date,
    notify,
    parse_expiry_label,
    parse_hhmm,
    size_contracts,
    target_expiry_for_now,
)

load_dotenv()


@dataclass
class Config:
    api_key: str
    api_secret: str
    live_env: bool
    target_pct: float
    candle_min_pct: float
    candle_max_pct: float
    strike_step: float
    itm_offset: float
    contract_size: float
    capital_inr: float
    premium_per_trade_inr: float
    max_contracts: int
    usdinr: float
    entry_cutoff: str
    flat_time: str
    expiry_buffer_min: float
    min_hours_to_expiry: float
    order_type: str
    slippage_pct: float
    expiry_time: str = "17:30"
    symbol_spot: str = "ETHUSD"
    underlying: str = "ETH"
    trail_mult: float = 1.0

    def validate(self, live: bool) -> list[str]:
        errs: list[str] = []
        if not (0 < self.target_pct < 2):
            errs.append("ETH_TARGET_PCT must be between 0 and 2")
        if not (0 <= self.candle_min_pct < self.candle_max_pct <= 2):
            errs.append("ETH_CANDLE_MIN_PCT must be < ETH_CANDLE_MAX_PCT")
        if self.premium_per_trade_inr <= 0 or self.capital_inr <= 0:
            errs.append("ETH_PREMIUM_PER_TRADE_INR and ETH_CAPITAL_INR must be > 0")
        if live and (not self.live_env or not self.api_key or not self.api_secret):
            errs.append("Live action requires DELTA_LIVE=1, DELTA_API_KEY, and DELTA_API_SECRET")
        return errs

    def summary(self) -> str:
        return (
            f"TARGET={self.target_pct:.2%} CANDLE={self.candle_min_pct:.3f}%..{self.candle_max_pct:.3f}% "
            f"STRIKE_STEP={self.strike_step:g} ITM={self.itm_offset:g} "
            f"PREMIUM/TRADE=Rs.{self.premium_per_trade_inr:g} CAPITAL=Rs.{self.capital_inr:g} "
            f"FLAT={self.flat_time} CUTOFF={self.entry_cutoff} EXPIRY={self.expiry_time}"
        )


def load_config() -> Config:
    return Config(
        api_key=os.environ["DELTA_API_KEY"],
        api_secret=os.environ["DELTA_API_SECRET"],
        live_env=os.environ["DELTA_LIVE"] == "1",
        target_pct=float(os.environ["ETH_TARGET_PCT"]),
        candle_min_pct=float(os.environ["ETH_CANDLE_MIN_PCT"]),
        candle_max_pct=float(os.environ["ETH_CANDLE_MAX_PCT"]),
        strike_step=float(os.environ["ETH_STRIKE_STEP"]),
        itm_offset=float(os.environ["ETH_ITM_OFFSET"]),
        contract_size=float(os.environ["ETH_CONTRACT_SIZE"]),
        capital_inr=float(os.environ["ETH_CAPITAL_INR"]),
        premium_per_trade_inr=float(os.environ["ETH_PREMIUM_PER_TRADE_INR"]),
        max_contracts=int(os.environ["ETH_MAX_CONTRACTS"]),
        usdinr=float(os.environ["ETH_USDINR"]),
        entry_cutoff=os.environ["ETH_ENTRY_CUTOFF_TIME"],
        flat_time=os.environ["ETH_FLAT_TIME"],
        expiry_buffer_min=float(os.environ["ETH_EXPIRY_BUFFER_MIN"]),
        min_hours_to_expiry=float(os.environ["ETH_MIN_HOURS_TO_EXPIRY"]),
        order_type=os.environ["ETH_ORDER_TYPE"],
        slippage_pct=float(os.environ["ETH_SLIPPAGE_PCT"]),
    )


def _safe_float(val) -> float | None:
    try:
        return float(val) if val is not None else None
    except (TypeError, ValueError):
        return None


def _spot_price(client: DeltaClient, symbol_spot: str) -> float | None:
    st = client.ticker(symbol_spot)
    if not st:
        return None
    return _safe_float(st.get("spot_price")) or _safe_float(st.get("close"))


def _option_mark(client: DeltaClient, symbol: str) -> float | None:
    tick = client.ticker(symbol)
    if not tick:
        return None
    q = tick.get("quotes") or {}
    return _safe_float(q.get("best_bid")) or _safe_float(tick.get("mark_price")) or _safe_float(tick.get("close"))


def _state_expiry_dt(state: dict | None, expiry_time: str) -> datetime | None:
    d = parse_expiry_label(state.get("expiry") if state else None)
    return expiry_dt_for_date(d, expiry_time) if d else None


def _close_and_record(
    cfg: Config,
    client: DeltaClient,
    state_store: JsonStateStore,
    trade_store: CsvTradeStorage,
    state: dict,
    now_ist: datetime,
    exit_price: float,
    exit_spot: float | None,
    exit_reason: str,
    is_missing: bool,
    live: bool,
    has_live_pos: bool,
    tag: str,
) -> str:
    product_id = int(state["product_id"])
    entry_price = float(state["entry_price"])
    contracts = int(state.get("contracts", 1))
    symbol = state["symbol"]

    if live and has_live_pos:
        order = client.place_order(product_id, contracts, "sell", "market_order", None, True, f"{tag}_{uuid.uuid4().hex[:10]}")
        fill = _safe_float((order or {}).get("average_fill_price"))
        if fill is not None:
            exit_price = fill
            is_missing = False
    elif not live:
        print(f"[dry-run] would sell {contracts} x {symbol} @ {exit_price:.2f} ({exit_reason})")

    pnl_pts = exit_price - entry_price
    pnl_inr = pnl_pts * cfg.contract_size * cfg.usdinr * contracts
    trade_store.append_trade({
        "Body Size": state.get("body_size"),
        "Entry Time": state.get("entry_time"),
        "Exit Time": now_ist.strftime("%Y-%m-%d %H:%M:%S"),
        "Entry Spot": state.get("entry_spot"),
        "Exit Spot": exit_spot,
        "Entry Price": entry_price,
        "Exit Price": round(exit_price, 2),
        "PnL": round(pnl_pts, 2),
        "Right": state.get("right"),
        "Strike": state.get("strike"),
        "Expiry": state.get("expiry"),
        "ExitReason": exit_reason,
        "IsMissing": "TRUE" if is_missing else "FALSE",
        "Contracts": contracts,
        "ProductId": product_id,
        "Symbol": symbol,
        "PremiumINR_per_contract": round(entry_price * cfg.contract_size * cfg.usdinr, 2),
        "PnL_INR": round(pnl_inr, 2),
        "EntryCandleOpen": state.get("candle_open"),
        "EntryCandleHigh": state.get("candle_high"),
        "EntryCandleLow": state.get("candle_low"),
        "EntryCandleClose": state.get("candle_close"),
    })
    state_store.clear()
    notify(f"ETH: EXIT ({exit_reason}) {symbol} @ {exit_price:.2f} PnL {pnl_pts:.2f} pts / Rs.{pnl_inr:.0f}")
    return f"exited_{exit_reason}"


def _reconcile(
    cfg: Config,
    client: DeltaClient,
    state_store: JsonStateStore,
    trade_store: CsvTradeStorage,
    state: dict | None,
    now_ist: datetime,
    live: bool,
) -> tuple[dict | None, list[dict], str | None]:
    positions: list[dict] = []
    if live:
        try:
            positions = client.positions()
        except Exception as e:
            print(f"[positions] error, holding: {e}")
            notify(f"ETH live: positions fetch failed, holding. {e}")
            return state, [], "positions_error"

    opt_pos = [
        p for p in positions
        if (_safe_float(p.get("size")) or 0.0) != 0.0
        and cfg.underlying in str(p.get("product_symbol") or p.get("symbol") or "")
    ]

    if state and not opt_pos and live:
        exp_dt = _state_expiry_dt(state, cfg.expiry_time)
        is_exp = (now_ist >= exp_dt) if exp_dt else (now_ist.time() >= parse_hhmm(cfg.expiry_time))
        reason = "EXPIRY" if is_exp else "MANUAL_CLOSE"
        entry_p = float(state.get("entry_price") or 0)
        last_m = _safe_float(state.get("last_mark")) or entry_p
        if last_m > 0:
            _close_and_record(
                cfg, client, state_store, trade_store, state, now_ist,
                exit_price=last_m,
                exit_spot=_safe_float(state.get("best_spot")) or _safe_float(state.get("entry_spot")),
                exit_reason=reason,
                is_missing=True,
                live=False,
                has_live_pos=False,
                tag="rec",
            )
        else:
            state_store.clear()
        state = None

    if opt_pos and not state:
        print("[reconcile] live position without state. Not managing.")
        notify(f"ETH live: unmanaged position {opt_pos[0].get('product_symbol')}")
        return None, opt_pos, "orphan_position"

    return state, opt_pos, None


def _manage_position(
    cfg: Config,
    client: DeltaClient,
    state_store: JsonStateStore,
    trade_store: CsvTradeStorage,
    state: dict,
    opt_pos: list[dict],
    now_ist: datetime,
    live: bool,
    flatten_only: bool,
) -> str:
    dummy = now_ist.date()
    flat_off = datetime.combine(dummy, parse_hhmm(cfg.expiry_time)) - datetime.combine(dummy, parse_hhmm(cfg.flat_time))
    exp_dt = _state_expiry_dt(state, cfg.expiry_time) or expiry_dt_for_date(now_ist.date(), cfg.expiry_time)
    is_past_expiry = now_ist >= exp_dt
    is_past_flat = now_ist >= (exp_dt - flat_off)

    symbol = state["symbol"]
    entry_price = float(state["entry_price"])
    last_mark = _safe_float(state.get("last_mark")) or entry_price
    mark = _option_mark(client, symbol)
    fallback_spot = _spot_price(client, cfg.symbol_spot) or _safe_float(state.get("best_spot")) or _safe_float(state.get("entry_spot"))

    if is_past_expiry:
        return _close_and_record(
            cfg, client, state_store, trade_store, state, now_ist,
            exit_price=mark if mark is not None else last_mark,
            exit_spot=fallback_spot,
            exit_reason="EXPIRY",
            is_missing=mark is None,
            live=live,
            has_live_pos=bool(opt_pos),
            tag="exp",
        )

    if mark is None:
        if is_past_flat or flatten_only:
            reason = "MANUAL_FLATTEN" if flatten_only and not is_past_flat else "FLAT"
            return _close_and_record(
                cfg, client, state_store, trade_store, state, now_ist,
                exit_price=last_mark,
                exit_spot=fallback_spot,
                exit_reason=reason,
                is_missing=True,
                live=live,
                has_live_pos=bool(opt_pos),
                tag="flat_m",
            )
        print("[manage] MISSING premium — holding.")
        return "missing_premium"

    current_spot = _spot_price(client, cfg.symbol_spot)
    if current_spot is None:
        print("[manage] MISSING spot — holding.")
        return "missing_spot"

    state["last_mark"] = mark
    state["last_mark_time"] = now_ist.strftime("%Y-%m-%d %H:%M:%S")
    ret = (mark - entry_price) / entry_price if entry_price > 0 else 0.0
    print(f"[manage] {symbol} entry={entry_price:.2f} mark={mark:.2f} ret={ret:.2%} spot={current_spot:.2f}")

    exit_reason = None
    if ret >= cfg.target_pct:
        exit_reason = "TARGET"
    elif flatten_only or is_past_flat:
        exit_reason = "FLAT" if is_past_flat else "MANUAL_FLATTEN"
    else:
        stop_sig = state.get("stop_loss_signal")
        trail_stop = float(state["trail_stop"])
        trail_offset = float(state["trail_offset"])
        best = _safe_float(state.get("best_spot")) or current_spot
        if stop_sig == "below":
            best = max(best, current_spot)
            new_stop = max(trail_stop, best - trail_offset)
        else:
            best = min(best, current_spot)
            new_stop = min(trail_stop, best + trail_offset)
        state["best_spot"] = best
        if new_stop != trail_stop:
            state["trail_stop"] = new_stop
            notify(f"ETH: Trail -> {new_stop:.2f}, best {best:.2f}")
        state_store.save(state)
        if (stop_sig == "below" and current_spot < trail_stop) or (stop_sig == "above" and current_spot > trail_stop):
            exit_reason = "TRAILING"

    if exit_reason:
        return _close_and_record(
            cfg, client, state_store, trade_store, state, now_ist,
            exit_price=mark,
            exit_spot=current_spot,
            exit_reason=exit_reason,
            is_missing=False,
            live=live,
            has_live_pos=bool(opt_pos),
            tag="exit",
        )

    print(f"[hold] {symbol} @ {mark:.2f}")
    return "holding"


def _enter_trade(cfg: Config, client: DeltaClient, state_store: JsonStateStore, now_ist: datetime, live: bool) -> str:
    dummy = now_ist.date()
    cutoff_off = datetime.combine(dummy, parse_hhmm(cfg.expiry_time)) - datetime.combine(dummy, parse_hhmm(cfg.entry_cutoff))
    target_expiry_dt, in_buffer = target_expiry_for_now(now_ist, cfg.expiry_time, cfg.expiry_buffer_min)

    if in_buffer:
        return "expiry_buffer"
    if now_ist >= (target_expiry_dt - cutoff_off):
        return "past_entry_cutoff"
    if (target_expiry_dt - now_ist).total_seconds() < cfg.min_hours_to_expiry * 3600:
        return "too_close_to_expiry"

    end_ts = int(now_ist.timestamp())
    candles = client.candles(cfg.symbol_spot, "15m", end_ts - 48 * 3600, end_ts)
    closed = [c for c in candles if int(c.get("time", 0)) + 900 <= end_ts]
    if len(closed) < 2:
        return "no_closed_candle"

    prev = closed[-1]
    try:
        o, h, l, c = float(prev["open"]), float(prev["high"]), float(prev["low"]), float(prev["close"])
    except (KeyError, TypeError, ValueError):
        return "bad_candle"

    body = abs(c - o)
    lo, hi = c * cfg.candle_min_pct / 100.0, c * cfg.candle_max_pct / 100.0
    print(f"[entry] prev candle O={o:.2f} H={h:.2f} L={l:.2f} C={c:.2f} body={body:.2f} filter {lo:.2f}..{hi:.2f}")
    if not (lo <= body <= hi):
        return "body_filter_fail"

    is_green = c > o
    right = "CE" if is_green else "PE"
    contract_type = "call_options" if is_green else "put_options"
    stop_sig = "below" if is_green else "above"

    current_spot = _spot_price(client, cfg.symbol_spot) or c
    atm = round(current_spot / cfg.strike_step) * cfg.strike_step
    itm_strike = atm - cfg.itm_offset if is_green else atm + cfg.itm_offset

    expiry_str = target_expiry_dt.strftime("%d-%m-%Y")
    expiry_label = target_expiry_dt.strftime("%d%b%Y").upper()
    match = next(
        (
            t for t in client.option_chain(expiry_str)
            if t.get("contract_type") == contract_type and (_safe_float(t.get("strike_price")) or 0.0) == float(itm_strike)
        ),
        None,
    )
    if not match:
        return "no_contract"

    quotes = match.get("quotes") or {}
    mark = _safe_float(match.get("mark_price"))
    best_ask = _safe_float(quotes.get("best_ask"))
    if mark is None and best_ask is None:
        return "missing_quote"

    entry_ref = mark if mark is not None else best_ask
    contracts = size_contracts(entry_ref, cfg.contract_size, cfg.usdinr, cfg.premium_per_trade_inr, cfg.capital_inr, cfg.max_contracts)
    if contracts <= 0:
        return "sizing_zero"

    product_id = int(match["product_id"])
    symbol = match.get("symbol") or f"{'C' if is_green else 'P'}-ETH-{int(itm_strike)}-{target_expiry_dt.strftime('%d%m%y')}"

    if live:
        if cfg.order_type == "market_order":
            order = client.place_order(product_id, contracts, "buy", "market_order", None, False, f"eth_ent_{uuid.uuid4().hex[:10]}")
            entry_price = _safe_float((order or {}).get("average_fill_price")) or entry_ref
        else:
            limit = (best_ask if best_ask is not None else entry_ref) * (1 + cfg.slippage_pct / 100.0)
            order = client.place_order(product_id, contracts, "buy", "limit_order", limit, False, f"eth_ent_{uuid.uuid4().hex[:10]}")
            if not order:
                notify(f"ETH live: ENTRY FAILED {symbol}")
                return "entry_failed"
            fill_price = None
            for _ in range(8):
                st = client.get_order(int(order["id"]))
                if st and st.get("state") == "closed":
                    fill_price = _safe_float(st.get("average_fill_price")) or limit
                    break
                time.sleep(5)
            if fill_price is None:
                #client.cancel_order(int(order["id"]), product_id)
                notify(f"ETH live: entry limit not filled in 40s, verify it manually {symbol}")
                return "entry_not_filled"
            entry_price = fill_price
    else:
        entry_price = best_ask if best_ask is not None else entry_ref
        print(f"[dry-run] would buy {contracts} x {symbol} @ {entry_price:.2f}")

    ts_str = now_ist.strftime("%Y-%m-%d %H:%M:%S")
    state_store.save({
        "date": now_ist.strftime("%Y-%m-%d"),
        "candle_open": o,
        "candle_high": h,
        "candle_low": l,
        "candle_close": c,
        "body_size": body,
        "candle_color": "green" if is_green else "red",
        "stop_loss_signal": stop_sig,
        "trail_offset": (h - l) * cfg.trail_mult,
        "trail_stop": l if is_green else h,
        "best_spot": current_spot,
        "entry_spot": current_spot,
        "entry_time": ts_str,
        "entry_price": entry_price,
        "contracts": contracts,
        "product_id": product_id,
        "symbol": symbol,
        "right": right,
        "strike": itm_strike,
        "expiry": expiry_label,
        "last_mark": entry_price,
        "last_mark_time": ts_str,
    })
    notify(f"ETH: {right} {symbol} x{contracts} @ {entry_price:.2f} entered.")
    return "entered"


def execute_once(
    cfg: Config,
    client: DeltaClient,
    state_store: JsonStateStore,
    trade_store: CsvTradeStorage,
    live: bool,
    flatten_only: bool = False,
) -> str:
    now_ist = datetime.now(IST)
    state = state_store.load()
    state, opt_pos, err = _reconcile(cfg, client, state_store, trade_store, state, now_ist, live)
    if err:
        return err
    if state:
        return _manage_position(cfg, client, state_store, trade_store, state, opt_pos, now_ist, live, flatten_only)
    if flatten_only:
        print("[flatten] no open position.")
        return "no_position"
    return _enter_trade(cfg, client, state_store, now_ist, live)


def main() -> int:
    ap = argparse.ArgumentParser(description="ETH Intuitive Candles runner")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--live", action="store_true")
    g.add_argument("--dry-run", action="store_true")
    g.add_argument("--flatten", action="store_true")
    ap.add_argument("--check-config", action="store_true")
    args = ap.parse_args()

    cfg = load_config()
    live = True if args.flatten else (bool(args.live) and not bool(args.dry_run))
    errs = cfg.validate(live=live)
    if args.check_config:
        print(cfg.summary())
        for e in errs:
            print(f"ERROR: {e}")
        return 2 if errs else 0
    if errs:
        for e in errs:
            print(f"CONFIG ERROR: {e}")
        return 2

    print(f"[delta_intuitive_live] {datetime.now(IST).isoformat()} live={live} {cfg.summary()}")
    try:
        base = Path(__file__).resolve().parent
        client = DeltaClient(cfg.api_key, cfg.api_secret, underlying=cfg.underlying)
        state_store = JsonStateStore(base / "state_eth.json")
        trade_store = CsvTradeStorage(base / "eth_live_trades.csv")
        result = execute_once(cfg, client, state_store, trade_store, live=live, flatten_only=bool(args.flatten))
        print(f"[delta_intuitive_live] result={result}")
        return 0
    except Exception as e:
        print(f"[delta_intuitive_live] FATAL: {e}")
        traceback.print_exc()
        notify(f"ETH live: FATAL {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())