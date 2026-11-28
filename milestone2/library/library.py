"""Library Management System - business logic (CS-4347 Milestone 2).

All public methods live on :class:`Library`. Mutating methods return a
:class:`Result` (ok / message / data) instead of raising, so a GUI (Milestone 3)
can show ``message`` directly. Every method that depends on "today" accepts an
optional ``as_of`` date so late-fine behaviour can be demonstrated and tested.
"""
import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Iterable, Optional

import mysql.connector
from mysql.connector import errorcode

LOAN_LIMIT = 3                      # max active loans per borrower
LOAN_DAYS = 14                      # loan period in calendar days
FINE_PER_DAY = Decimal("0.25")      # $0.25 per late day
MAX_CHECKIN_BATCH = 3               # spec: check in 1-3 loans at a time
SSN_RE = re.compile(r"^\d{3}-\d{2}-\d{4}$")


@dataclass
class Result:
    ok: bool
    message: str
    data: Any = None

    def __bool__(self):
        return self.ok


def _fail(msg, data=None):
    return Result(False, msg, data)


def _ok(msg, data=None):
    return Result(True, msg, data)


def _like(token: str) -> str:
    """Escape LIKE wildcards in user input and wrap for substring matching."""
    token = token.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{token}%"


def _norm_isbn(value: str) -> str:
    return re.sub(r"[\s-]", "", value or "").upper()


def _money(value) -> Decimal:
    return Decimal(value or 0).quantize(Decimal("0.01"))


class Library:
    def __init__(self, conn):
        self.conn = conn

    # ------------------------------------------------------------------ utils
    def _today(self, as_of: Optional[date]) -> date:
        return as_of or date.today()

    def _rows(self, cur, sql, params=()):
        cur.execute(sql, params)
        return cur.fetchall()

    def _begin(self):
        if self.conn.in_transaction:
            self.conn.rollback()
        self.conn.start_transaction()

    # ----------------------------------------------------------------- search
    def search(self, query: str, limit: Optional[int] = 200):
        """Case-insensitive substring search over ISBN, title and author names.

        The query is split on whitespace; every word must match at least one of
        (ISBN-10, ISBN-13, title, any author name) - so ``"will"`` finds author
        "William Jones", author "Sam Williamson" and a title containing
        "Williamsburg", while ``"algebra dawn"`` narrows to one book.
        A complete ISBN (10 or 13 chars) returns at most one book.

        Returns a list of dicts: isbn, title, authors (comma separated), status
        ("IN" / "OUT").
        """
        tokens = (query or "").split()
        if not tokens:
            return []
        cur = self.conn.cursor(dictionary=True)
        try:
            exact = _norm_isbn(query)
            if len(tokens) == 1 and len(exact) in (10, 13):
                ids = self._rows(cur, "SELECT Isbn FROM BOOK WHERE Isbn=%s OR Isbn13=%s", (exact, exact))
                if ids:
                    return self._book_rows(cur, "b.Isbn = %s", [ids[0]["Isbn"]], 1)

            conds, params = [], []
            for t in tokens:
                p = _like(t)
                conds.append(
                    "(b.Isbn LIKE %s OR b.Isbn13 LIKE %s OR b.Title LIKE %s OR EXISTS ("
                    "SELECT 1 FROM BOOK_AUTHORS ba JOIN AUTHORS a ON a.Author_id = ba.Author_id "
                    "WHERE ba.Isbn = b.Isbn AND a.Name LIKE %s))"
                )
                params += [p, p, p, p]
            return self._book_rows(cur, " AND ".join(conds), params, limit)
        finally:
            cur.close()

    def _book_rows(self, cur, where, params, limit):
        sql = (
            "SELECT b.Isbn AS isbn, b.Title AS title, "
            " (SELECT GROUP_CONCAT(a.Name ORDER BY a.Name SEPARATOR ', ') FROM BOOK_AUTHORS ba "
            "  JOIN AUTHORS a ON a.Author_id = ba.Author_id WHERE ba.Isbn = b.Isbn) AS authors, "
            " CASE WHEN EXISTS (SELECT 1 FROM BOOK_LOANS l WHERE l.Isbn = b.Isbn AND l.Date_in IS NULL) "
            "      THEN 'OUT' ELSE 'IN' END AS status "
            "FROM BOOK b WHERE " + where + " ORDER BY b.Title, b.Isbn"
        )
        if limit:
            sql += f" LIMIT {int(limit)}"
        rows = self._rows(cur, sql, params)
        for r in rows:
            r["authors"] = r["authors"] or ""
        return rows

    # --------------------------------------------------------------- checkout
    def checkout(self, isbn: str, card_id: str, as_of: Optional[date] = None) -> Result:
        """Create a BOOK_LOANS row for (isbn, card_id). Due date = today + 14 days."""
        today = self._today(as_of)
        isbn_in = _norm_isbn(isbn)
        card = (card_id or "").strip().upper()
        if not isbn_in or not card:
            return _fail("Both an ISBN and a Borrower ID (card id) are required.")

        cur = self.conn.cursor(dictionary=True)
        try:
            self._begin()
            # Lock borrower + book rows so concurrent checkouts serialize.
            b = self._rows(cur, "SELECT Card_id, Bname FROM BORROWER WHERE Card_id=%s FOR UPDATE", (card,))
            if not b:
                self.conn.rollback()
                return _fail(f"Checkout failed: no borrower with card id {card}.")
            book = self._rows(cur, "SELECT Isbn, Title FROM BOOK WHERE Isbn=%s OR Isbn13=%s FOR UPDATE",
                              (isbn_in, isbn_in))
            if not book:
                self.conn.rollback()
                return _fail(f"Checkout failed: no book with ISBN {isbn_in}.")
            book = book[0]

            out = self._rows(cur, "SELECT Card_id FROM BOOK_LOANS WHERE Isbn=%s AND Date_in IS NULL",
                             (book["Isbn"],))
            if out:
                who = "you already have it checked out" if out[0]["Card_id"] == card else "it is checked out"
                self.conn.rollback()
                return _fail(f"Checkout failed: '{book['Title']}' ({book['Isbn']}) is not available - {who}.")

            # Bring this borrower's fines up to date, then block on any unpaid fine.
            self._refresh(cur, today, card_id=card)
            unpaid = self._rows(
                cur,
                "SELECT SUM(f.Fine_amt) AS total FROM FINES f JOIN BOOK_LOANS l ON l.Loan_id=f.Loan_id "
                "WHERE l.Card_id=%s AND f.Paid=FALSE AND f.Fine_amt > 0", (card,))[0]["total"]
            if unpaid:
                self.conn.rollback()
                return _fail(f"Checkout failed: {card} has unpaid fines totalling ${_money(unpaid)}. "
                             "Fines must be paid before borrowing.")

            n = self._rows(cur, "SELECT COUNT(*) AS n FROM BOOK_LOANS WHERE Card_id=%s AND Date_in IS NULL",
                           (card,))[0]["n"]
            if n >= LOAN_LIMIT:
                self.conn.rollback()
                return _fail(f"Checkout failed: {card} already has {n} active loans "
                             f"(maximum {LOAN_LIMIT}). Return a book first.")

            due = today + timedelta(days=LOAN_DAYS)
            cur.execute("INSERT INTO BOOK_LOANS (Isbn, Card_id, Date_out, Due_date) VALUES (%s,%s,%s,%s)",
                        (book["Isbn"], card, today, due))
            loan_id = cur.lastrowid
            self.conn.commit()
            return _ok(f"Checked out '{book['Title']}' to {b[0]['Bname']} ({card}). Due {due.isoformat()}.",
                       {"loan_id": loan_id, "isbn": book["Isbn"], "card_id": card,
                        "date_out": today, "due_date": due})
        except mysql.connector.Error as e:
            self.conn.rollback()
            return _fail(f"Checkout failed (database error): {e}")
        finally:
            cur.close()

    # ---------------------------------------------------------------- checkin
    def find_loans(self, query: str = "", include_returned: bool = False, limit: Optional[int] = 200):
        """Locate loans by ISBN, borrower card id and/or any substring of borrower name.

        Whitespace-separated words are ANDed; each must match the ISBN (10 or 13),
        the card id or the borrower name. By default only books still checked out.
        """
        conds, params = [], []
        if not include_returned:
            conds.append("l.Date_in IS NULL")
        for t in (query or "").split():
            p = _like(t)
            conds.append("(l.Isbn LIKE %s OR bk.Isbn13 LIKE %s OR l.Card_id LIKE %s OR br.Bname LIKE %s)")
            params += [p, p, p, p]
        sql = (
            "SELECT l.Loan_id AS loan_id, l.Isbn AS isbn, bk.Title AS title, l.Card_id AS card_id, "
            "br.Bname AS borrower, l.Date_out AS date_out, l.Due_date AS due_date, l.Date_in AS date_in "
            "FROM BOOK_LOANS l JOIN BOOK bk ON bk.Isbn=l.Isbn JOIN BORROWER br ON br.Card_id=l.Card_id "
            + ("WHERE " + " AND ".join(conds) if conds else "")
            + " ORDER BY l.Due_date, l.Loan_id"
        )
        if limit:
            sql += f" LIMIT {int(limit)}"
        cur = self.conn.cursor(dictionary=True)
        try:
            return self._rows(cur, sql, params)
        finally:
            cur.close()

    def checkin(self, loan_ids: Iterable[int], as_of: Optional[date] = None) -> Result:
        """Check in 1-3 loans (all-or-nothing). Sets Date_in and records any fine."""
        today = self._today(as_of)
        ids = sorted({int(i) for i in loan_ids})
        if not ids:
            return _fail("Select at least one loan to check in.")
        if len(ids) > MAX_CHECKIN_BATCH:
            return _fail(f"Select at most {MAX_CHECKIN_BATCH} loans to check in at a time.")

        cur = self.conn.cursor(dictionary=True)
        try:
            self._begin()
            ph = ",".join(["%s"] * len(ids))
            loans = self._rows(
                cur, f"SELECT l.Loan_id, l.Isbn, l.Card_id, l.Date_out, l.Due_date, l.Date_in, bk.Title "
                     f"FROM BOOK_LOANS l JOIN BOOK bk ON bk.Isbn=l.Isbn WHERE l.Loan_id IN ({ph}) FOR UPDATE", ids)
            found = {r["Loan_id"]: r for r in loans}
            missing = [i for i in ids if i not in found]
            if missing:
                self.conn.rollback()
                return _fail(f"Check-in failed: no such loan id(s): {', '.join(map(str, missing))}.")
            for r in loans:
                if r["Date_in"] is not None:
                    self.conn.rollback()
                    return _fail(f"Check-in failed: loan {r['Loan_id']} ('{r['Title']}') was already "
                                 f"returned on {r['Date_in'].isoformat()}.")
                if today < r["Date_out"]:
                    self.conn.rollback()
                    return _fail(f"Check-in failed: check-in date {today} is before the check-out date "
                                 f"{r['Date_out']} for loan {r['Loan_id']}.")
            cur.execute(f"UPDATE BOOK_LOANS SET Date_in=%s WHERE Loan_id IN ({ph})", [today] + ids)
            self._refresh(cur, today, loan_ids=ids)
            fines = {r["Loan_id"]: r["Fine_amt"] for r in self._rows(
                cur, f"SELECT Loan_id, Fine_amt FROM FINES WHERE Loan_id IN ({ph})", ids)}
            self.conn.commit()

            details, parts = [], []
            for r in loans:
                fine = _money(fines.get(r["Loan_id"], 0))
                details.append({"loan_id": r["Loan_id"], "isbn": r["Isbn"], "title": r["Title"],
                                "date_in": today, "fine": fine})
                parts.append(f"'{r['Title']}'" + (f" (late - fine ${fine})" if fine > 0 else ""))
            return _ok(f"Checked in {len(loans)} book(s): " + "; ".join(parts) + ".", details)
        except mysql.connector.Error as e:
            self.conn.rollback()
            return _fail(f"Check-in failed (database error): {e}")
        finally:
            cur.close()

    # --------------------------------------------------------------- borrowers
    def create_borrower(self, name: str, ssn: str, address: str,
                        phone: Optional[str] = None, email: Optional[str] = None) -> Result:
        """Create a borrower with an auto-generated card id (ID + 6 digits)."""
        name = " ".join((name or "").split())
        address = (address or "").strip()
        digits = re.sub(r"\D", "", ssn or "")
        if not name:
            return _fail("Borrower not created: name is required.")
        if not (ssn or "").strip():
            return _fail("Borrower not created: SSN is required.")
        if not address:
            return _fail("Borrower not created: address is required.")
        if len(digits) != 9:
            return _fail("Borrower not created: SSN must have 9 digits (format ###-##-####).")
        ssn_fmt = f"{digits[:3]}-{digits[3:5]}-{digits[5:]}"
        phone = (phone or "").strip() or None
        email = (email or "").strip() or None
        parts = name.split(" ")
        first, last = parts[0], (parts[-1] if len(parts) > 1 else None)

        cur = self.conn.cursor(dictionary=True)
        try:
            dup = self._rows(cur, "SELECT Card_id, Bname FROM BORROWER WHERE Ssn=%s", (ssn_fmt,))
            if dup:
                return _fail(f"Borrower not created: SSN {ssn_fmt} already has a library card "
                             f"({dup[0]['Card_id']}, {dup[0]['Bname']}). Only one card per person.")
            for _ in range(5):  # retry if another session grabs the same card id first
                row = self._rows(cur, "SELECT MAX(CAST(SUBSTRING(Card_id, 3) AS UNSIGNED)) AS m "
                                      "FROM BORROWER WHERE Card_id REGEXP '^ID[0-9]{6}$'")[0]
                card = f"ID{(row['m'] or 0) + 1:06d}"
                try:
                    cur.execute(
                        "INSERT INTO BORROWER (Card_id, Ssn, Bname, First_name, Last_name, Email, Address, Phone) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                        (card, ssn_fmt, name, first, last, email, address, phone))
                except mysql.connector.IntegrityError as e:
                    if e.errno == errorcode.ER_DUP_ENTRY and "uq_borrower_ssn" in str(e):
                        return _fail(f"Borrower not created: SSN {ssn_fmt} already has a library card.")
                    if e.errno == errorcode.ER_DUP_ENTRY:
                        continue
                    raise
                return _ok(f"Created borrower {name} with card id {card}.", {"card_id": card})
            return _fail("Borrower not created: could not allocate a card id, please retry.")
        except mysql.connector.Error as e:
            return _fail(f"Borrower not created (database error): {e}")
        finally:
            cur.close()

    # ------------------------------------------------------------------ fines
    def refresh_fines(self, as_of: Optional[date] = None) -> Result:
        """Create/update FINES rows for every late loan (the nightly batch job).

        returned late : (Date_in - Due_date) days * $0.25
        still out late: (today   - Due_date) days * $0.25
        Existing unpaid rows are updated only if the amount changed; paid rows are untouched.
        """
        today = self._today(as_of)
        cur = self.conn.cursor(dictionary=True)
        try:
            self._begin()
            created, updated = self._refresh(cur, today)
            self.conn.commit()
            return _ok(f"Fines refreshed as of {today}: {created} created, {updated} updated.",
                       {"created": created, "updated": updated})
        except mysql.connector.Error as e:
            self.conn.rollback()
            return _fail(f"Fine refresh failed (database error): {e}")
        finally:
            cur.close()

    def _refresh(self, cur, today, card_id=None, loan_ids=None):
        where, params = [], [today, today]
        if card_id is not None:
            where.append("l.Card_id=%s")
            params.append(card_id)
        if loan_ids:
            where.append("l.Loan_id IN (%s)" % ",".join(["%s"] * len(loan_ids)))
            params += list(loan_ids)
        rows = self._rows(
            cur,
            "SELECT l.Loan_id, DATEDIFF(COALESCE(l.Date_in, %s), l.Due_date) AS days_late, "
            "f.Fine_amt AS cur_amt, f.Paid AS paid "
            "FROM BOOK_LOANS l LEFT JOIN FINES f ON f.Loan_id = l.Loan_id "
            "WHERE DATEDIFF(COALESCE(l.Date_in, %s), l.Due_date) > 0"
            + ("".join(" AND " + w for w in where)), params)
        created = updated = 0
        for r in rows:
            amt = (Decimal(r["days_late"]) * FINE_PER_DAY).quantize(Decimal("0.01"))
            if r["cur_amt"] is None:
                cur.execute("INSERT INTO FINES (Loan_id, Fine_amt, Paid) VALUES (%s,%s,FALSE)",
                            (r["Loan_id"], amt))
                created += 1
            elif not r["paid"] and Decimal(r["cur_amt"]) != amt:
                cur.execute("UPDATE FINES SET Fine_amt=%s WHERE Loan_id=%s AND Paid=FALSE",
                            (amt, r["Loan_id"]))
                updated += 1
            # paid rows: do nothing
        return created, updated

    def list_fines(self, include_paid: bool = False, card_id: Optional[str] = None,
                   as_of: Optional[date] = None, refresh: bool = True):
        """Fines grouped by borrower (SUM of fine_amt per card id).

        include_paid=False (default) hides paid fines. Each row: card_id, borrower,
        total (sum of the fines shown), unpaid, loans (number of fined loans shown),
        still_out (unpaid fines on books not yet returned - these cannot be paid yet).
        """
        if refresh:
            self.refresh_fines(as_of)
        conds, params = [], []
        if not include_paid:
            conds.append("f.Paid = FALSE")
        if card_id:
            conds.append("l.Card_id = %s")
            params.append(card_id.strip().upper())
        sql = (
            "SELECT l.Card_id AS card_id, br.Bname AS borrower, SUM(f.Fine_amt) AS total, "
            "SUM(CASE WHEN f.Paid = FALSE THEN f.Fine_amt ELSE 0 END) AS unpaid, "
            "COUNT(*) AS loans, "
            "SUM(CASE WHEN f.Paid = FALSE AND l.Date_in IS NULL THEN 1 ELSE 0 END) AS still_out "
            "FROM FINES f JOIN BOOK_LOANS l ON l.Loan_id = f.Loan_id "
            "JOIN BORROWER br ON br.Card_id = l.Card_id "
            + ("WHERE " + " AND ".join(conds) if conds else "")
            + " GROUP BY l.Card_id, br.Bname ORDER BY l.Card_id"
        )
        cur = self.conn.cursor(dictionary=True)
        try:
            rows = self._rows(cur, sql, params)
        finally:
            cur.close()
        for r in rows:
            r["total"], r["unpaid"] = _money(r["total"]), _money(r["unpaid"])
            r["loans"], r["still_out"] = int(r["loans"]), int(r["still_out"])
        return rows

    def fine_details(self, card_id: str, include_paid: bool = False):
        """Per-loan fine rows for one borrower (drill-down under list_fines)."""
        cur = self.conn.cursor(dictionary=True)
        try:
            rows = self._rows(
                cur,
                "SELECT l.Loan_id AS loan_id, l.Isbn AS isbn, bk.Title AS title, l.Due_date AS due_date, "
                "l.Date_in AS date_in, f.Fine_amt AS fine_amt, f.Paid AS paid "
                "FROM FINES f JOIN BOOK_LOANS l ON l.Loan_id=f.Loan_id JOIN BOOK bk ON bk.Isbn=l.Isbn "
                "WHERE l.Card_id=%s" + ("" if include_paid else " AND f.Paid=FALSE") + " ORDER BY l.Due_date",
                (card_id.strip().upper(),))
        finally:
            cur.close()
        for r in rows:
            r["fine_amt"], r["paid"] = _money(r["fine_amt"]), bool(r["paid"])
        return rows

    def pay_fines(self, card_id: str, amount=None, as_of: Optional[date] = None) -> Result:
        """Record payment of ALL of a borrower's unpaid fines (no partial payments).

        Rejected if any unpaid fine is on a book not yet returned, or if ``amount``
        is given and differs from the amount owed.
        """
        today = self._today(as_of)
        card = (card_id or "").strip().upper()
        cur = self.conn.cursor(dictionary=True)
        try:
            self._begin()
            if not self._rows(cur, "SELECT 1 FROM BORROWER WHERE Card_id=%s FOR UPDATE", (card,)):
                self.conn.rollback()
                return _fail(f"Payment failed: no borrower with card id {card}.")
            self._refresh(cur, today, card_id=card)
            rows = self._rows(
                cur,
                "SELECT f.Loan_id, f.Fine_amt, l.Isbn, l.Date_in FROM FINES f "
                "JOIN BOOK_LOANS l ON l.Loan_id=f.Loan_id WHERE l.Card_id=%s AND f.Paid=FALSE FOR UPDATE",
                (card,))
            if not rows:
                self.conn.rollback()
                return _fail(f"Payment failed: {card} has no unpaid fines.")
            out = [r for r in rows if r["Date_in"] is None]
            if out:
                self.conn.rollback()
                isbns = ", ".join(r["Isbn"] for r in out)
                return _fail(f"Payment failed: fines cannot be paid while the book is still out "
                             f"(ISBN {isbns}). Check it in first.")
            total = _money(sum(Decimal(r["Fine_amt"]) for r in rows))
            if amount is not None and _money(amount) != total:
                self.conn.rollback()
                return _fail(f"Payment failed: {card} owes exactly ${total}; partial or excess "
                             f"payments (${_money(amount)}) are not accepted.")
            ph = ",".join(["%s"] * len(rows))
            cur.execute(f"UPDATE FINES SET Paid=TRUE WHERE Paid=FALSE AND Loan_id IN ({ph})",
                        [r["Loan_id"] for r in rows])
            self.conn.commit()
            return _ok(f"Recorded payment of ${total} for {card} ({len(rows)} fine(s) cleared).",
                       {"card_id": card, "amount": total, "fines_cleared": len(rows)})
        except mysql.connector.Error as e:
            self.conn.rollback()
            return _fail(f"Payment failed (database error): {e}")
        finally:
            cur.close()
