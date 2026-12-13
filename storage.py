from __future__ import annotations

import csv
from pathlib import Path

TRADE_FIELDS = [
    "Body Size", "Entry Time", "Exit Time", "Entry Spot", "Exit Spot",
    "Entry Price", "Exit Price", "PnL", "Right", "Strike", "Expiry",
    "ExitReason", "IsMissing", "Contracts", "ProductId", "Symbol",
    "PremiumINR_per_contract", "PnL_INR", "EntryCandleOpen", "EntryCandleHigh",
    "EntryCandleLow", "EntryCandleClose",
]


class CsvTradeStorage:
    def __init__(self, path: Path):
        self.path = path

    def append_trade(self, row: dict) -> None:
        exists = self.path.exists()
        with open(self.path, "a", newline="") as f:
            w = csv.DictWriter(f, fieldnames=TRADE_FIELDS)
            if not exists:
                w.writeheader()
            w.writerow({k: row.get(k, "") for k in TRADE_FIELDS})

    def today_trades(self, today_str: str) -> list[dict]:
        if not self.path.exists():
            return []
        with open(self.path) as f:
            return [r for r in csv.DictReader(f) if (r.get("Entry Time") or "")[:10] == today_str and r.get("Exit Time")]

    def today_pnl_inr(self, today_str: str) -> float:
        return sum(float(r.get("PnL_INR") or 0) for r in self.today_trades(today_str) if r.get("PnL_INR"))