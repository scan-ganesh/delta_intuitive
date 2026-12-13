from __future__ import annotations

from datetime import datetime, timedelta, time as dtime
from zoneinfo import ZoneInfo
import os, dotenv, requests

dotenv.load_dotenv()

IST = ZoneInfo("Asia/Kolkata")


def parse_hhmm(s: str) -> dtime:
    h, m = s.split(":")
    return dtime(int(h), int(m))


def parse_expiry_label(label) -> datetime.date | None:
    if not label:
        return None
    try:
        return datetime.strptime(str(label).strip(), "%d%b%Y").date()
    except Exception:
        return None


def expiry_dt_for_date(d, expiry_time: str) -> datetime:
    return datetime.combine(d, parse_hhmm(expiry_time), tzinfo=IST)


def target_expiry_for_now(now_ist: datetime, expiry_time: str, buffer_min: float):
    today_exp = expiry_dt_for_date(now_ist.date(), expiry_time)
    tomorrow_exp = today_exp + timedelta(days=1)
    if now_ist < today_exp:
        return today_exp, False
    if now_ist < today_exp + timedelta(minutes=buffer_min):
        return tomorrow_exp, True
    return tomorrow_exp, False


def size_contracts(mark_price: float, contract_size: float, usdinr: float, premium_per_trade_inr: float, capital_inr: float, max_contracts: int) -> int:
    if not mark_price or mark_price <= 0:
        return 0
    cost_per_contract_inr = mark_price * contract_size * usdinr
    if cost_per_contract_inr <= 0:
        return 0
    n = max(1, min(int(premium_per_trade_inr // cost_per_contract_inr), max_contracts))
    max_by_capital = int(capital_inr // cost_per_contract_inr)
    return min(n, max(1, max_by_capital))


def notify(msg: str) -> None:
    print(f"[notify] {msg}", flush=True)
    token = os.getenv("TELEGRAM_FROM")
    chat_id = os.getenv("TELEGRAM_TO")
    if not token or not chat_id:
        print("I could not find TELEGRAM_FROM or TELEGRAM_TO in the environment variables. Skipping notification.", flush=True)
        return
    try:
        requests.post(
            f"https://api.telegram.org/{token}/sendMessage",
            json={"chat_id": chat_id, "text": msg},
            timeout=5,
        )
    except Exception as e:
        print(f"[notify] failed: {e}", flush=True)