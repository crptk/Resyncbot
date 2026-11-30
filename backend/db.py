"""Shared PostgreSQL connection pool powered by psycopg (v3) + psycopg_pool."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg_pool import ConnectionPool

from config import Config

logger = logging.getLogger("ResyncBot.db")

_pool: ConnectionPool | None = None


def get_pool() -> ConnectionPool:
    """Return the lazily initialized global psycopg3 connection pool."""
    global _pool
    if _pool is None:
        if not Config.DATABASE_URL:
            raise RuntimeError("DATABASE_URL is not configured")
        _pool = ConnectionPool(
            conninfo=Config.DATABASE_URL,
            min_size=1,
            max_size=10,
            open=True,
        )
        logger.info("Initialized PostgreSQL connection pool (min=1, max=10)")
    return _pool


@contextmanager
def get_connection() -> Iterator[psycopg.Connection]:
    """Yield a pooled psycopg3 connection."""
    with get_pool().connection() as conn:
        yield conn


def close_pool() -> None:
    """Close the global connection pool on shutdown."""
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None
        logger.info("Closed PostgreSQL connection pool")
