from __future__ import annotations

import os
from pathlib import Path
from flask import Flask, jsonify, request

from delta_client import DeltaClient
from delta_intuitive_live import execute_once, load_config
from firestore_store import FirestoreStateStore, FirestoreTradeStorage
from state_store import JsonStateStore
from storage import CsvTradeStorage

app = Flask(__name__)


@app.post("/run")
def run_job():
    payload = request.get_json(silent=True) or {}
    mode = payload.get("mode", request.args.get("mode", "dry_run"))
    backend = payload.get("backend", os.getenv("STORAGE_BACKEND", "firestore"))

    cfg = load_config()
    flatten_only = mode == "flatten"
    live = True if flatten_only else (mode == "live" and cfg.live_env)

    errs = cfg.validate(live=live)
    if errs:
        return jsonify({"ok": False, "errors": errs}), 400

    client = DeltaClient(cfg.api_key, cfg.api_secret, underlying=cfg.underlying)
    if backend == "local":
        base = Path(__file__).resolve().parent
        state_store = JsonStateStore(base / "state_eth.json")
        trade_store = CsvTradeStorage(base / "eth_live_trades.csv")
    else:
        state_store = FirestoreStateStore()
        trade_store = FirestoreTradeStorage()

    result = execute_once(cfg, client, state_store, trade_store, live=live, flatten_only=flatten_only)
    return jsonify({"ok": True, "mode": mode, "live": live, "result": result})