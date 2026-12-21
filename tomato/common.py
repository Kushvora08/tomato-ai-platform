from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

DB_PATH = Path(os.getenv("TOMATO_DB", "./data/tomato.db"))
REDIS_URL = os.getenv("TOMATO_REDIS_URL", "redis://localhost:6379/0")


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB_PATH, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    return db


def init_db() -> None:
    with connect() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS teams (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, rpm INTEGER NOT NULL DEFAULT 60,
          budget_inr REAL NOT NULL DEFAULT 5000, spent_inr REAL NOT NULL DEFAULT 0,
          monthly_tokens INTEGER NOT NULL DEFAULT 0, monthly_tokens_budget INTEGER NOT NULL DEFAULT 5000000,
          blocked_topics TEXT NOT NULL DEFAULT '[]',
          policy TEXT NOT NULL DEFAULT 'balanced', created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS api_keys (
          key_hash TEXT PRIMARY KEY, team_id TEXT NOT NULL, label TEXT NOT NULL,
          active INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS traces (
          id TEXT PRIMARY KEY, team_id TEXT, model TEXT, provider TEXT, route TEXT,
          input_tokens INTEGER, output_tokens INTEGER, cost_inr REAL, latency_ms REAL,
          cache_hit INTEGER, fallback INTEGER, status TEXT, created_at REAL, pii_redacted INTEGER
        );
        CREATE TABLE IF NOT EXISTS prompts (
          name TEXT NOT NULL, version INTEGER NOT NULL, template TEXT NOT NULL,
          active INTEGER NOT NULL DEFAULT 0, updated_at REAL NOT NULL,
          PRIMARY KEY(name, version)
        );
        CREATE TABLE IF NOT EXISTS eval_runs (
          id TEXT PRIMARY KEY, name TEXT, status TEXT, result_json TEXT, created_at REAL
        );
        CREATE TABLE IF NOT EXISTS cache_entries (
          id TEXT PRIMARY KEY, team_id TEXT NOT NULL, vector_json TEXT NOT NULL,
          response_json TEXT NOT NULL, created_at REAL NOT NULL, expires_at REAL NOT NULL
        );
        """)
        team_columns = {r["name"] for r in db.execute("PRAGMA table_info(teams)")}
        if "monthly_tokens_budget" not in team_columns:
            db.execute("ALTER TABLE teams ADD COLUMN monthly_tokens_budget INTEGER NOT NULL DEFAULT 5000000")
        if not db.execute("SELECT 1 FROM teams WHERE id='team-tomato-demo'").fetchone():
            db.execute("INSERT INTO teams(id,name,rpm,budget_inr,policy,created_at) VALUES(?,?,?,?,?,?)",
                       ("team-tomato-demo", "Customer Care", 120, 2500, "balanced", time.time()))
        if not db.execute("SELECT 1 FROM prompts WHERE name='refund-resolution' AND version=1").fetchone():
            db.execute("INSERT INTO prompts VALUES(?,?,?,?,?)", ("refund-resolution", 1,
                       "Resolve refund requests with empathy. Order: {{order_id}}. Policy: {{policy}}.", 0, time.time()))
            db.execute("INSERT INTO prompts VALUES(?,?,?,?,?)", ("refund-resolution", 2,
                       "You are Tomato Care. Check the order before deciding. Be warm, concise, and cite the exact refund policy. Order: {{order_id}}. Policy: {{policy}}.", 1, time.time()))


def key_digest(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def get_team_for_key(key: str) -> dict[str, Any] | None:
    with connect() as db:
        row = db.execute("SELECT t.* FROM teams t JOIN api_keys k ON t.id=k.team_id WHERE k.key_hash=? AND k.active=1", (key_digest(key),)).fetchone()
    return dict(row) if row else None


PHONE = re.compile(r"(?<!\w)(?:\+?91[\s.-]?)?[6-9]\d{4}[\s.-]?\d{5}(?!\w)")
EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
AADHAAR = re.compile(r"(?<!\d)\d{4}[ -]?\d{4}[ -]?\d{4}(?!\d)")
PAN = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b", re.I)


def redact(text: str) -> tuple[str, int]:
    count = 0
    for pattern, label in ((PHONE, "PHONE"), (EMAIL, "EMAIL"), (AADHAAR, "AADHAAR"), (PAN, "PAN")):
        text, matches = pattern.subn(f"[REDACTED_{label}]", text)
        count += matches
    return text, count


def redact_messages(messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    total = 0
    result = []
    for message in messages:
        item = dict(message)
        content = item.get("content")
        if isinstance(content, str):
            item["content"], hits = redact(content)
            total += hits
        elif isinstance(content, list):
            parts = []
            for part in content:
                p = dict(part) if isinstance(part, dict) else part
                if isinstance(p, dict) and isinstance(p.get("text"), str):
                    p["text"], hits = redact(p["text"])
                    total += hits
                parts.append(p)
            item["content"] = parts
        result.append(item)
    return result, total


def embed(text: str, dims: int = 384) -> list[float]:
    """Small deterministic local embedding using word and character n-grams."""
    words = re.findall(r"[a-z0-9]+", text.lower())
    features = words + [f"{a}_{b}" for a, b in zip(words, words[1:])]
    features += [text.lower()[i:i + 3] for i in range(max(0, len(text) - 2))]
    vector = [0.0] * dims
    for token in features:
        digest = hashlib.blake2b(token.encode(), digest_size=8).digest()
        index = int.from_bytes(digest[:4], "little") % dims
        vector[index] += 1.0 if digest[4] & 1 else -1.0
    magnitude = sum(x * x for x in vector) ** 0.5 or 1
    return [x / magnitude for x in vector]


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def json_response(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)
