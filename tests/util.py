"""Shared test fixtures."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from ledger.config import Config
from ledger.store import LedgerStore

MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"


class StoreTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.db_path = self.base / "ledger.db"
        self.store = LedgerStore.open(
            self.db_path, config=self.config(read_receipt=False)
        )
        self.entity = self.store.create_entity("Ent A", actor="admin")
        self.actor = self.store.create_principal("Agent A", "agent", actor="admin")
        self.entity_b = self.store.create_entity("Ent B", actor="admin")

    def config(
        self, *, read_receipt: bool = False, require_shared: bool = False
    ) -> Config:
        """A scratch config; both receipt rules are off unless a test wants them.

        The shipped default is on for both (M7 ``enabled``, M8 ``require_shared``);
        a fixture that is not about receipts turns them off, and a test that is
        turns on exactly the rule it exercises.
        """
        return Config(
            db_path=self.db_path,
            migrations_dir=MIGRATIONS,
            anchor_dir=self.base / "anchors",
            backup_dir=self.base / "backups",
            read_receipt_enabled=read_receipt,
            read_receipt_require_shared=require_shared,
        )

    def set_read_receipt(
        self,
        enabled: bool = True,
        window_seconds: int = 900,
        require_shared: bool = False,
    ) -> None:
        """Turn the receipt gates on for a test after the store is open.

        ``require_shared`` defaults to False here so an M7 test exercises the
        same-entity rule alone; the M8 tests ask for it explicitly.
        """
        self.store.config = replace(
            self.store.config,
            read_receipt_enabled=enabled,
            read_receipt_window_seconds=window_seconds,
            read_receipt_require_shared=require_shared,
        )

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    # -- helpers ----------------------------------------------------------

    def open_item(self, *, entity: str | None = None, owner: str | None = None, **data):
        payload = {
            "label": "Invoice",
            "title": "Contractor invoice",
            "owner": owner or self.actor,
        }
        payload.update(data)
        return self.store.append_event(
            entity=entity or self.entity,
            actor=self.actor,
            type="item.opened",
            data=payload,
        )

    def raw(self, sql: str, params: tuple = ()) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(sql, params)
            conn.commit()
        finally:
            conn.close()

    def raw_query(self, sql: str, params: tuple = ()) -> list[tuple]:
        conn = sqlite3.connect(str(self.db_path))
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()
