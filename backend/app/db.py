from __future__ import annotations
import json
from pathlib import Path
from datetime import datetime, timezone
from sqlalchemy import create_engine, MetaData, Table, Column, Integer, String, Float, Text, DateTime, JSON, select, insert, delete, update, func
from .config import settings

url = settings.database_url
if url.startswith("postgres://"):
    url = "postgresql+psycopg://" + url[len("postgres://"):]
elif url.startswith("postgresql://"):
    url = "postgresql+psycopg://" + url[len("postgresql://"):]
engine = create_engine(url, pool_pre_ping=True, future=True,
                       connect_args={"check_same_thread": False} if url.startswith("sqlite") else {})
md = MetaData()

pdf_records = Table("pdf_records", md,
                    Column("id", Integer, primary_key=True), Column("page", Float), Column("ticker", String(16)),
                    Column("date", String(10)), Column("expiry", String(10)), Column("status", String(10)),
                    Column("direction", String(10)), Column("data", JSON))

strategies = Table("strategies", md,
                   Column("id", Integer, primary_key=True, autoincrement=True), Column("created_at", DateTime),
                   Column("symbol", String(16)), Column("expiry", String(10)), Column("label", String(120)),
                   Column("status", String(12), default="OPEN"), Column("legs", JSON), Column("futures", JSON),
                   Column("params", JSON), Column("snapshot", JSON))

journal = Table("journal", md,
                Column("id", Integer, primary_key=True, autoincrement=True), Column("created_at", DateTime),
                Column("date", String(10)), Column("symbol", String(16)), Column("expiry", String(10)),
                Column("investment", Float), Column("legs", JSON), Column("futures_qty", Float), Column("futures_entry", Float),
                Column("futures_exit", Float), Column("booked_pnl", Float), Column("mm_pnl", Float), Column("end_date", String(10)),
                Column("status", String(12)), Column("direction", String(12)), Column("notes", Text), Column("strategy_id", Integer))


def init():
    md.create_all(engine)
    with engine.begin() as c:
        n = c.execute(select(func.count()).select_from(pdf_records)).scalar()
        if not n:
            recs = json.loads((Path(__file__).parent / "data" / "pdf_records.json").read_text())
            c.execute(insert(pdf_records), [{"page": r["page"], "ticker": r["tkr"], "date": r["date"], "expiry": r["exp"],
                                             "status": r["status"], "direction": r.get("direction"), "data": r} for r in recs])


def now():
    return datetime.now(timezone.utc)
