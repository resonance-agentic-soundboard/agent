import sqlite3
from pathlib import Path
from typing import Optional

from app.config import DATA_DIR

DB_PATH = DATA_DIR / "agent_memory.db"


def connect_db(db_path: Optional[Path] = None) -> sqlite3.Connection:
    """Opens a WAL-enabled SQLite connection with consistent timeout and row factory."""
    target = db_path or DB_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=10.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=10000;")
    return conn
