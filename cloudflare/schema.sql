-- D1 schema (already applied to osit-terminal on 2026-12-15; safe to re-run)
CREATE TABLE IF NOT EXISTS strategies (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT, symbol TEXT, expiry TEXT, label TEXT, status TEXT DEFAULT 'OPEN', legs TEXT, futures TEXT, params TEXT, snapshot TEXT);
CREATE TABLE IF NOT EXISTS journal (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT, date TEXT, symbol TEXT, expiry TEXT, investment REAL, legs TEXT, futures_qty REAL, futures_entry REAL, futures_exit REAL, booked_pnl REAL, mm_pnl REAL, end_date TEXT, status TEXT, direction TEXT, notes TEXT, strategy_id INTEGER);
CREATE TABLE IF NOT EXISTS jobs (key TEXT PRIMARY KEY, kind TEXT, body TEXT, status TEXT, created_at INTEGER, error TEXT);
