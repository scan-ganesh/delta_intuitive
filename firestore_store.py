from __future__ import annotations

from google.cloud import firestore


class FirestoreStateStore:
    def __init__(self, doc_path: str = "eth_bot/state"):
        self.db = firestore.Client()
        col, doc = doc_path.split("/", 1)
        self.doc_ref = self.db.collection(col).document(doc)

    def load(self) -> dict | None:
        snap = self.doc_ref.get()
        return snap.to_dict() if snap.exists else None

    def save(self, state: dict) -> None:
        self.doc_ref.set(state)

    def clear(self) -> None:
        self.doc_ref.delete()


class FirestoreTradeStorage:
    def __init__(self, collection_name: str = "eth_trades"):
        self.col = firestore.Client().collection(collection_name)

    def append_trade(self, row: dict) -> None:
        self.col.add(row)