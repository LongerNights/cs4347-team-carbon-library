"""Create the schema and load the M1 CSV data into MySQL.

    python setup_db.py            # creates database LIBRARY_DB_NAME (default 'library')
    python setup_db.py --no-data  # schema only

Uses plain INSERTs, so MySQL's local_infile setting is not required.
"""
import csv
import getpass
import os
import re
import sys

import mysql.connector

from library import db

HERE = os.path.dirname(os.path.abspath(__file__))
BATCH = 5000


def schema_statements(dbname):
    with open(os.path.join(HERE, "schema.sql"), encoding="utf-8") as fh:
        sql = fh.read()
    sql = re.sub(r"--[^\n]*", "", sql)
    stmts = [s.strip() for s in sql.split(";") if s.strip()]
    # Drop CREATE DATABASE / USE: the target schema name is configurable.
    return [s for s in stmts if not re.match(r"(CREATE DATABASE|USE)\b", s, re.I)]


def load_csv(cur, table, cols, filename, nullable=()):
    path = os.path.join(HERE, "data", filename)
    marks = ",".join(["%s"] * len(cols))
    sql = f"INSERT INTO {table} ({','.join(cols)}) VALUES ({marks})"
    total, batch = 0, []
    with open(path, encoding="utf-8", newline="") as fh:
        rd = csv.reader(fh)
        next(rd)
        for row in rd:
            row = [(v if not (v == "" and c in nullable) else None) for v, c in zip(row, cols)]
            batch.append(row)
            if len(batch) >= BATCH:
                cur.executemany(sql, batch)
                total += len(batch)
                batch = []
    if batch:
        cur.executemany(sql, batch)
        total += len(batch)
    print(f"  {table}: {total} rows")


def main():
    dbname = os.environ.get("LIBRARY_DB_NAME", "library")
    if "LIBRARY_DB_PASSWORD" not in os.environ and sys.stdin.isatty():
        pw = getpass.getpass(f"MySQL password for {db.settings()['user']} (blank for none): ")
    else:
        pw = None
    conn = db.connect(database="", password=pw)
    cur = conn.cursor()
    cur.execute(f"CREATE DATABASE IF NOT EXISTS `{dbname}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
    cur.execute(f"USE `{dbname}`")
    cur.execute("SET FOREIGN_KEY_CHECKS=0")
    for s in schema_statements(dbname):
        cur.execute(s)
    cur.execute("SET FOREIGN_KEY_CHECKS=1")
    print(f"Schema created in database '{dbname}'.")
    if "--no-data" not in sys.argv:
        print("Loading data...")
        load_csv(cur, "BOOK", ["Isbn", "Isbn13", "Title"], "books.csv", nullable=("Isbn13",))
        load_csv(cur, "AUTHORS", ["Author_id", "Name"], "authors.csv")
        load_csv(cur, "BOOK_AUTHORS", ["Author_id", "Isbn"], "book_authors.csv")
        load_csv(cur, "BORROWER",
                 ["Card_id", "Ssn", "Bname", "First_name", "Last_name", "Email", "Address", "Phone"],
                 "borrowers.csv", nullable=("First_name", "Last_name", "Email", "Phone"))
    conn.close()
    print("Done.")


if __name__ == "__main__":
    main()
