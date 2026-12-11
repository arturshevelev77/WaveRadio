"""Хранилище SQLite: аккаунты, сессии и станции."""
import sqlite3
import threading


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(str(path), check_same_thread=False, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA busy_timeout=5000;
            CREATE TABLE IF NOT EXISTS users(
                id INTEGER PRIMARY KEY, name TEXT UNIQUE COLLATE NOCASE NOT NULL,
                salt BLOB NOT NULL, hash BLOB NOT NULL, iters INTEGER NOT NULL, created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS sessions(
                th TEXT PRIMARY KEY, user_id INTEGER NOT NULL, expires REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS stations(
                id TEXT PRIMARY KEY, owner_id INTEGER NOT NULL, name TEXT NOT NULL, freq REAL NOT NULL,
                descr TEXT NOT NULL, public INTEGER NOT NULL, settings TEXT NOT NULL,
                sources TEXT NOT NULL, tracks TEXT NOT NULL, rev INTEGER NOT NULL,
                created REAL NOT NULL, updated REAL NOT NULL);
            """)
            self.db.commit()

    def q(self, sql, args=(), one=False, commit=False):
        with self.lock:
            cur = self.db.execute(sql, args)
            rows = cur.fetchone() if one else cur.fetchall()
            if commit:
                self.db.commit()
            return rows

    def close(self):
        with self.lock:
            self.db.close()
