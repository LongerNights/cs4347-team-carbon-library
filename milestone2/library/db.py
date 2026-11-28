"""Database connection helper (MySQL).

Settings come from environment variables so no credentials live in source:
  LIBRARY_DB_HOST (localhost)  LIBRARY_DB_PORT (3306)  LIBRARY_DB_USER (root)
  LIBRARY_DB_PASSWORD ("")     LIBRARY_DB_NAME (library)
"""
import os

import mysql.connector


def settings(database=None):
    return {
        "host": os.environ.get("LIBRARY_DB_HOST", "localhost"),
        "port": int(os.environ.get("LIBRARY_DB_PORT", "3306")),
        "user": os.environ.get("LIBRARY_DB_USER", "root"),
        "password": os.environ.get("LIBRARY_DB_PASSWORD", ""),
        "database": database if database is not None else os.environ.get("LIBRARY_DB_NAME", "library"),
    }


def connect(database=None, password=None):
    """Open a connection. Pass database='' to connect without selecting a schema."""
    cfg = settings(database)
    if password is not None:
        cfg["password"] = password
    if not cfg["database"]:
        del cfg["database"]
    conn = mysql.connector.connect(charset="utf8mb4", autocommit=True, **cfg)
    cur = conn.cursor()
    cur.execute("SET SESSION group_concat_max_len = 1000000")  # long author lists
    cur.close()
    return conn
