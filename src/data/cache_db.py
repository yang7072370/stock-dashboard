"""SQLite incremental cache for TW/US market data, chips, and fundamentals."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

import pandas as pd


class MarketCacheDB:
    """Lightweight SQLite cache to minimize API calls and prevent rate limits."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS universe (
                    ticker TEXT PRIMARY KEY,
                    market TEXT NOT NULL,
                    code TEXT NOT NULL,
                    name TEXT NOT NULL,
                    sector TEXT DEFAULT '',
                    sub_industry TEXT DEFAULT '',
                    exchange TEXT DEFAULT '',
                    turnover REAL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS daily_prices (
                    ticker TEXT NOT NULL,
                    trade_date TEXT NOT NULL,
                    open REAL,
                    high REAL,
                    low REAL,
                    close REAL,
                    volume REAL,
                    PRIMARY KEY (ticker, trade_date)
                );
                CREATE INDEX IF NOT EXISTS idx_prices_ticker_date
                    ON daily_prices (ticker, trade_date);

                CREATE TABLE IF NOT EXISTS tw_chips_daily (
                    code TEXT NOT NULL,
                    trade_date TEXT NOT NULL,
                    foreign_net REAL DEFAULT 0,
                    trust_net REAL DEFAULT 0,
                    dealer_net REAL DEFAULT 0,
                    total_inst_net REAL DEFAULT 0,
                    margin_balance REAL,
                    margin_change REAL,
                    short_balance REAL,
                    short_change REAL,
                    PRIMARY KEY (code, trade_date)
                );
                CREATE INDEX IF NOT EXISTS idx_tw_chips_code_date
                    ON tw_chips_daily (code, trade_date);

                CREATE TABLE IF NOT EXISTS fundamentals (
                    ticker TEXT PRIMARY KEY,
                    market TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS metadata (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).isoformat()

    def get_meta(self, key: str) -> tuple[str | None, datetime | None]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value, updated_at FROM metadata WHERE key = ?", (key,)
            ).fetchone()
            if not row:
                return None, None
            return row["value"], datetime.fromisoformat(row["updated_at"])

    def set_meta(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO metadata (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                """,
                (key, value, self._now_iso()),
            )

    def upsert_universe(self, rows: Iterable[dict[str, Any]]) -> None:
        now = self._now_iso()
        records = [
            (
                r["ticker"],
                r["market"],
                r.get("code", r["ticker"]),
                r.get("name", r["ticker"]),
                r.get("sector", ""),
                r.get("sub_industry", ""),
                r.get("exchange", ""),
                float(r.get("turnover", 0) or 0),
                now,
            )
            for r in rows
        ]
        if not records:
            return
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO universe (
                    ticker, market, code, name, sector, sub_industry, exchange, turnover, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(ticker) DO UPDATE SET
                    market=excluded.market,
                    code=excluded.code,
                    name=CASE WHEN excluded.name != '' THEN excluded.name ELSE universe.name END,
                    sector=CASE WHEN excluded.sector != '' THEN excluded.sector ELSE universe.sector END,
                    sub_industry=CASE WHEN excluded.sub_industry != '' THEN excluded.sub_industry ELSE universe.sub_industry END,
                    exchange=CASE WHEN excluded.exchange != '' THEN excluded.exchange ELSE universe.exchange END,
                    turnover=CASE WHEN excluded.turnover > 0 THEN excluded.turnover ELSE universe.turnover END,
                    updated_at=excluded.updated_at
                """,
                records,
            )

    def get_universe(self, market: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM universe WHERE market = ? ORDER BY turnover DESC",
                (market,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_latest_price_dates(self, tickers: Iterable[str]) -> dict[str, str]:
        tickers_list = list(tickers)
        if not tickers_list:
            return {}
        result: dict[str, str] = {}
        with self._connect() as conn:
            # Chunk queries to stay well below SQLite's variable limit
            for i in range(0, len(tickers_list), 400):
                chunk = tickers_list[i : i + 400]
                placeholders = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"SELECT ticker, MAX(trade_date) AS max_d FROM daily_prices WHERE ticker IN ({placeholders}) GROUP BY ticker",
                    chunk,
                ).fetchall()
                for r in rows:
                    result[r["ticker"]] = r["max_d"]
        return result

    def upsert_prices_df(self, ticker: str, df: pd.DataFrame) -> None:
        if df is None or df.empty:
            return
        records = []
        for idx, row in df.iterrows():
            d_str = idx.strftime("%Y-%m-%d") if hasattr(idx, "strftime") else str(idx)[:10]
            c = row.get("Close")
            if pd.isna(c):
                continue
            records.append(
                (
                    ticker,
                    d_str,
                    None if pd.isna(row.get("Open")) else float(row["Open"]),
                    None if pd.isna(row.get("High")) else float(row["High"]),
                    None if pd.isna(row.get("Low")) else float(row["Low"]),
                    float(c),
                    0.0 if pd.isna(row.get("Volume")) else float(row["Volume"]),
                )
            )
        if not records:
            return
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO daily_prices (ticker, trade_date, open, high, low, close, volume)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(ticker, trade_date) DO UPDATE SET
                    open=excluded.open,
                    high=excluded.high,
                    low=excluded.low,
                    close=excluded.close,
                    volume=excluded.volume
                """,
                records,
            )

    def load_prices(self, ticker: str, days: int = 380) -> pd.DataFrame:
        cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
        with self._connect() as conn:
            df = pd.read_sql_query(
                """
                SELECT trade_date, open AS Open, high AS High, low AS Low, close AS Close, volume AS Volume
                FROM daily_prices
                WHERE ticker = ? AND trade_date >= ?
                ORDER BY trade_date ASC
                """,
                conn,
                params=(ticker, cutoff),
            )
        if df.empty:
            return df
        df["trade_date"] = pd.to_datetime(df["trade_date"])
        return df.set_index("trade_date")

    def upsert_tw_chips(self, rows: Iterable[dict[str, Any]]) -> None:
        records = [
            (
                str(r["code"]).strip(),
                r["trade_date"],
                float(r.get("foreign_net", 0) or 0),
                float(r.get("trust_net", 0) or 0),
                float(r.get("dealer_net", 0) or 0),
                float(r.get("total_inst_net", 0) or 0),
                r.get("margin_balance"),
                r.get("margin_change"),
                r.get("short_balance"),
                r.get("short_change"),
            )
            for r in rows
        ]
        if not records:
            return
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO tw_chips_daily (
                    code, trade_date, foreign_net, trust_net, dealer_net, total_inst_net,
                    margin_balance, margin_change, short_balance, short_change
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(code, trade_date) DO UPDATE SET
                    foreign_net=excluded.foreign_net,
                    trust_net=excluded.trust_net,
                    dealer_net=excluded.dealer_net,
                    total_inst_net=excluded.total_inst_net,
                    margin_balance=COALESCE(excluded.margin_balance, tw_chips_daily.margin_balance),
                    margin_change=COALESCE(excluded.margin_change, tw_chips_daily.margin_change),
                    short_balance=COALESCE(excluded.short_balance, tw_chips_daily.short_balance),
                    short_change=COALESCE(excluded.short_change, tw_chips_daily.short_change)
                """,
                records,
            )

    def upsert_tw_margin(self, rows: Iterable[dict[str, Any]]) -> None:
        records = [
            (
                str(r["code"]).strip(),
                r["trade_date"],
                r.get("margin_balance"),
                r.get("margin_change"),
                r.get("short_balance"),
                r.get("short_change"),
            )
            for r in rows
        ]
        if not records:
            return
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO tw_chips_daily (
                    code, trade_date, margin_balance, margin_change, short_balance, short_change
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(code, trade_date) DO UPDATE SET
                    margin_balance=excluded.margin_balance,
                    margin_change=excluded.margin_change,
                    short_balance=excluded.short_balance,
                    short_change=excluded.short_change
                """,
                records,
            )

    def get_cached_tw_chip_dates(self, limit: int = 15) -> set[str]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT trade_date FROM tw_chips_daily WHERE total_inst_net != 0 ORDER BY trade_date DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return {r["trade_date"] for r in rows}

    def load_tw_chips(self, code: str, limit_days: int = 15) -> pd.DataFrame:
        with self._connect() as conn:
            df = pd.read_sql_query(
                """
                SELECT * FROM tw_chips_daily
                WHERE code = ?
                ORDER BY trade_date DESC
                LIMIT ?
                """,
                conn,
                params=(str(code).strip(), limit_days),
            )
        if df.empty:
            return df
        return df.sort_values("trade_date").reset_index(drop=True)

    def upsert_fundamentals(self, items: Iterable[tuple[str, str, dict[str, Any]]]) -> None:
        now = self._now_iso()
        records = [
            (ticker, market, json.dumps(payload, ensure_ascii=False), now)
            for ticker, market, payload in items
        ]
        if not records:
            return
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO fundamentals (ticker, market, payload_json, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(ticker) DO UPDATE SET
                    market=excluded.market,
                    payload_json=excluded.payload_json,
                    updated_at=excluded.updated_at
                """,
                records,
            )

    def get_fundamentals(
        self, tickers: Iterable[str], max_age_days: int | None = None
    ) -> dict[str, dict[str, Any]]:
        tickers_list = list(tickers)
        if not tickers_list:
            return {}
        cutoff = (
            datetime.now(timezone.utc) - timedelta(days=max_age_days)
            if max_age_days is not None
            else None
        )
        result: dict[str, dict[str, Any]] = {}
        with self._connect() as conn:
            for i in range(0, len(tickers_list), 400):
                chunk = tickers_list[i : i + 400]
                placeholders = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"SELECT ticker, payload_json, updated_at FROM fundamentals WHERE ticker IN ({placeholders})",
                    chunk,
                ).fetchall()
                for r in rows:
                    if cutoff is not None:
                        try:
                            upd = datetime.fromisoformat(r["updated_at"])
                            if upd < cutoff:
                                continue
                        except ValueError:
                            pass
                    try:
                        result[r["ticker"]] = json.loads(r["payload_json"])
                    except json.JSONDecodeError:
                        continue
        return result
