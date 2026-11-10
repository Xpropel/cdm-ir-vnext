"""Persistent, sample-aware cache for CDM-IR semantic LLM calls.

Cache key = sha256(model + reasoning_effort + prompt + canonical output
schema + sampling attempt index).  The sampling attempt index is part of
the key on purpose: several tasks (levels / labels / scope_binding /
rebar) call the provider twice with the same prompt and merge the two
samples for consistency checking.  Without the index both samples would
collapse into one cached answer and the consistency check would become
meaningless.

Evidence discipline: every lookup is appended to ``cache-events.jsonl``
next to the database, and cache hits are reported truthfully through
``LLMResponse.cache_hit``.
"""

from __future__ import annotations

import argparse
import datetime as _datetime
import hashlib
import json
import os
import sqlite3
import threading
from pathlib import Path
from typing import Any, Mapping


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CACHE_DIR = PROJECT_ROOT / ".llm-cache"
CACHE_DIR_ENVIRONMENT_VARIABLE = "CDM_IR_LLM_CACHE_DIR"
CACHE_TOGGLE_ENVIRONMENT_VARIABLE = "CDM_IR_LLM_CACHE"
DATABASE_FILENAME = "llm-cache.sqlite"
EVENT_LOG_FILENAME = "cache-events.jsonl"


def cache_enabled_by_default() -> bool:
    """Cache is on unless CDM_IR_LLM_CACHE is set to 0/false/off."""

    value = os.environ.get(CACHE_TOGGLE_ENVIRONMENT_VARIABLE, "1")
    return value.strip().lower() not in {"0", "false", "off", "no"}


def default_cache_dir() -> Path:
    value = os.environ.get(CACHE_DIR_ENVIRONMENT_VARIABLE)
    return Path(value).expanduser().resolve() if value else DEFAULT_CACHE_DIR


def request_key(
    *,
    prompt: str,
    schema_canonical: str | None,
    model: str,
    reasoning_effort: str,
) -> str:
    """Base key of one semantic request, before the sampling index."""

    material = json.dumps(
        {
            "prompt": prompt,
            "output_schema": schema_canonical,
            "model": model,
            "reasoning_effort": reasoning_effort,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def cache_key(base_key: str, sample_index: int) -> str:
    return hashlib.sha256(
        f"{base_key}|sample:{int(sample_index)}".encode("utf-8")
    ).hexdigest()


def canonical_schema(schema_text: str | None) -> str | None:
    """Canonicalize a schema JSON text so formatting does not split keys."""

    if schema_text is None:
        return None
    try:
        parsed = json.loads(schema_text)
    except json.JSONDecodeError:
        return schema_text
    return json.dumps(
        parsed, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )


class LLMCache:
    """SQLite-backed response cache, one row per (request, sample_index)."""

    def __init__(self, cache_dir: str | Path | None = None) -> None:
        self.cache_dir = (
            Path(cache_dir).expanduser().resolve()
            if cache_dir is not None
            else default_cache_dir()
        )
        self.database_path = self.cache_dir / DATABASE_FILENAME
        self.event_log_path = self.cache_dir / EVENT_LOG_FILENAME
        self._event_lock = threading.Lock()

    def get(
        self,
        *,
        base_key: str,
        sample_index: int,
    ) -> dict[str, Any] | None:
        """Return the stored response record or None, logging the lookup."""

        key = cache_key(base_key, sample_index)
        if not self.database_path.is_file():
            return None
        connection = self._connect()
        try:
            row = connection.execute(
                """
                SELECT response_text, model, reasoning_effort, created_at
                FROM llm_cache WHERE cache_key = ?
                """,
                (key,),
            ).fetchone()
            if row is None:
                return None
            connection.execute(
                """
                UPDATE llm_cache
                SET hit_count = hit_count + 1, last_hit_at = ?
                WHERE cache_key = ?
                """,
                (_utc_now(), key),
            )
            connection.commit()
        finally:
            connection.close()
        self._log_event(key, sample_index, hit=True, model=row[1])
        return {
            "response_text": row[0],
            "model": row[1],
            "reasoning_effort": row[2],
            "created_at": row[3],
        }

    def put(
        self,
        *,
        base_key: str,
        sample_index: int,
        prompt: str,
        schema_canonical: str | None,
        model: str,
        reasoning_effort: str,
        response_text: str,
    ) -> str:
        key = cache_key(base_key, sample_index)
        connection = self._connect()
        try:
            connection.execute(
                """
                INSERT OR REPLACE INTO llm_cache(
                    cache_key, base_key, sample_index, model,
                    reasoning_effort, prompt, output_schema,
                    response_text, created_at, hit_count, last_hit_at
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL)
                """,
                (
                    key,
                    base_key,
                    int(sample_index),
                    model,
                    reasoning_effort,
                    prompt,
                    schema_canonical,
                    response_text,
                    _utc_now(),
                ),
            )
            connection.commit()
        finally:
            connection.close()
        self._log_event(key, sample_index, hit=False, model=model)
        return key

    def clear(self) -> int:
        """Delete every cached response. Returns the removed row count."""

        if not self.database_path.is_file():
            return 0
        connection = self._connect()
        try:
            row = connection.execute("SELECT COUNT(*) FROM llm_cache").fetchone()
            removed = int(row[0]) if row else 0
            connection.execute("DELETE FROM llm_cache")
            connection.commit()
        except sqlite3.OperationalError:
            removed = 0
        finally:
            connection.close()
        return removed

    def entry_count(self) -> int:
        if not self.database_path.is_file():
            return 0
        connection = self._connect()
        try:
            row = connection.execute("SELECT COUNT(*) FROM llm_cache").fetchone()
        except sqlite3.OperationalError:
            return 0
        finally:
            connection.close()
        return int(row[0]) if row else 0

    def _connect(self) -> sqlite3.Connection:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.database_path, timeout=60.0, check_same_thread=False)
        self._create_schema(connection)
        return connection

    @staticmethod
    def _create_schema(connection: sqlite3.Connection) -> None:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS llm_cache(
                cache_key TEXT PRIMARY KEY,
                base_key TEXT NOT NULL,
                sample_index INTEGER NOT NULL,
                model TEXT NOT NULL,
                reasoning_effort TEXT NOT NULL,
                prompt TEXT NOT NULL,
                output_schema TEXT,
                response_text TEXT NOT NULL,
                created_at TEXT NOT NULL,
                hit_count INTEGER NOT NULL DEFAULT 0,
                last_hit_at TEXT
            )
            """
        )

    def _log_event(
        self,
        key: str,
        sample_index: int,
        *,
        hit: bool,
        model: str,
    ) -> None:
        event = {
            "cache_key": key,
            "sample_index": int(sample_index),
            "cache_hit": bool(hit),
            "model": model,
            "at": _utc_now(),
        }
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
            with self._event_lock:
                with self.event_log_path.open("a", encoding="utf-8") as stream:
                    stream.write(payload)
                    stream.write("\n")
        except OSError:
            pass


def _utc_now() -> str:
    return _datetime.datetime.now(_datetime.timezone.utc).isoformat()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manage the CDM-IR LLM cache")
    parser.add_argument("--cache-dir", default=None)
    parser.add_argument("--clear", action="store_true", help="delete all entries")
    parser.add_argument("--stats", action="store_true", help="print entry count")
    arguments = parser.parse_args(argv)
    cache = LLMCache(arguments.cache_dir)
    if arguments.clear:
        removed = cache.clear()
        print(f"removed {removed} cached responses from {cache.database_path}")
    if arguments.stats or not arguments.clear:
        print(f"{cache.entry_count()} cached responses in {cache.database_path}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
