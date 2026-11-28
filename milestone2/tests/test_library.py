"""Integration tests against a throwaway MySQL database (library_m2_test).

    set LIBRARY_DB_PASSWORD=...   (and LIBRARY_DB_USER/HOST if not root@localhost)
    python -m unittest discover -s tests -v
"""
import os
import sys
import unittest
from datetime import date, timedelta
from decimal import Decimal

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import mysql.connector  # noqa: E402

import setup_db  # noqa: E402
from library import Library, db  # noqa: E402

TEST_DB = "library_m2_test"
D0 = date(2025, 1, 1)


class LibraryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.conn = db.connect(database="")
        except mysql.connector.Error as e:
            raise unittest.SkipTest(f"MySQL not reachable (set LIBRARY_DB_* env vars): {e}")
        cur = cls.conn.cursor()
        cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB}")
        cur.execute(f"CREATE DATABASE {TEST_DB} CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
        cur.execute(f"USE {TEST_DB}")
        for s in setup_db.schema_statements(TEST_DB):
            cur.execute(s)
        cls.lib = Library(cls.conn)

    @classmethod
    def tearDownClass(cls):
        cur = cls.conn.cursor()
        cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB}")
        cls.conn.close()

    def setUp(self):
        cur = self.conn.cursor()
        cur.execute("SET FOREIGN_KEY_CHECKS=0")
        for t in ("FINES", "BOOK_LOANS", "BOOK_AUTHORS", "AUTHORS", "BORROWER", "BOOK"):
            cur.execute(f"TRUNCATE TABLE {t}")
        cur.execute("SET FOREIGN_KEY_CHECKS=1")
        cur.executemany("INSERT INTO BOOK (Isbn, Isbn13, Title) VALUES (%s,%s,%s)", [
            ("0923398364", "9780923398361", "Houses of Williamsburg, Virginia"),
            ("0891787631", "9780891787631", "College Algebra"),
            ("619875682X", None, "Wills and Trusts for Retirement"),
            ("0000000001", None, "Book One"), ("0000000002", None, "Book Two"),
            ("0000000003", None, "Book Three"), ("0000000004", None, "Book Four"),
        ])
        cur.executemany("INSERT INTO AUTHORS (Author_id, Name) VALUES (%s,%s)",
                        [(1, "William Jones"), (2, "Sam Williamson"), (3, "Dawn Smith")])
        cur.executemany("INSERT INTO BOOK_AUTHORS (Author_id, Isbn) VALUES (%s,%s)",
                        [(3, "0923398364"), (1, "0923398364"), (2, "0891787631")])
        cur.executemany("INSERT INTO BORROWER (Card_id, Ssn, Bname, Address) VALUES (%s,%s,%s,%s)", [
            ("ID000001", "111-11-1111", "Ann Alpha", "1 A St"),
            ("ID000002", "222-22-2222", "Bob Beta", "2 B St"),
        ])

    # --- search
    def test_search_substring_case_insensitive(self):
        rows = self.lib.search("WILL")
        self.assertEqual({r["isbn"] for r in rows}, {"0923398364", "0891787631", "619875682X"})
        house = next(r for r in rows if r["isbn"] == "0923398364")
        self.assertEqual(house["authors"], "Dawn Smith, William Jones")
        self.assertEqual(house["status"], "IN")

    def test_search_full_isbn_single_and_status(self):
        self.assertTrue(self.lib.checkout("0891787631", "ID000001", D0))
        rows = self.lib.search("0891787631")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "OUT")
        self.assertEqual(len(self.lib.search("9780891787631")), 1)

    def test_search_wildcards_are_literal_and_tokens_and(self):
        self.assertEqual(self.lib.search("%"), [])
        self.assertEqual([r["isbn"] for r in self.lib.search("algebra williamson")], ["0891787631"])

    # --- checkout
    def test_checkout_due_date_and_duplicate(self):
        r = self.lib.checkout("0000000001", "ID000001", D0)
        self.assertTrue(r.ok)
        self.assertEqual(r.data["due_date"], D0 + timedelta(days=14))
        self.assertFalse(self.lib.checkout("0000000001", "ID000002", D0))   # someone else
        again = self.lib.checkout("0000000001", "ID000001", D0)             # same borrower
        self.assertFalse(again.ok)
        self.assertIn("not available", again.message)

    def test_checkout_limit_three(self):
        for i in (1, 2, 3):
            self.assertTrue(self.lib.checkout(f"000000000{i}", "ID000001", D0))
        r = self.lib.checkout("0000000004", "ID000001", D0)
        self.assertFalse(r.ok)
        self.assertIn("maximum 3", r.message)

    def test_checkout_unknown_borrower_or_book(self):
        self.assertFalse(self.lib.checkout("0000000001", "ID999999", D0))
        self.assertFalse(self.lib.checkout("9999999999", "ID000001", D0))

    def test_checkout_blocked_by_unpaid_fine(self):
        self.lib.checkout("0000000001", "ID000001", D0)
        self.lib.checkin([1], D0 + timedelta(days=14 + 4))      # 4 days late -> $1.00
        r = self.lib.checkout("0000000002", "ID000001", D0 + timedelta(days=20))
        self.assertFalse(r.ok)
        self.assertIn("$1.00", r.message)

    def test_checkout_blocked_by_estimated_fine_on_overdue_book(self):
        self.lib.checkout("0000000001", "ID000001", D0)
        r = self.lib.checkout("0000000002", "ID000001", D0 + timedelta(days=14 + 2))
        self.assertFalse(r.ok)

    # --- checkin / loans lookup
    def test_find_loans_and_checkin(self):
        self.lib.checkout("0000000001", "ID000001", D0)
        self.lib.checkout("0000000002", "ID000002", D0)
        self.assertEqual(len(self.lib.find_loans("")), 2)
        self.assertEqual(len(self.lib.find_loans("beta")), 1)           # name substring
        self.assertEqual(len(self.lib.find_loans("ID000001")), 1)       # card id
        self.assertEqual(len(self.lib.find_loans("0000000002")), 1)     # isbn
        loan = self.lib.find_loans("alpha")[0]
        r = self.lib.checkin([loan["loan_id"]], D0 + timedelta(days=3))
        self.assertTrue(r.ok)
        self.assertEqual(self.lib.find_loans("alpha"), [])
        self.assertFalse(self.lib.checkin([loan["loan_id"]], D0 + timedelta(days=4)))  # already in
        self.assertFalse(self.lib.checkin([], D0))
        self.assertFalse(self.lib.checkin([1, 2, 3, 4], D0))

    def test_checkin_is_all_or_nothing(self):
        self.lib.checkout("0000000001", "ID000001", D0)
        r = self.lib.checkin([1, 999], D0 + timedelta(days=1))
        self.assertFalse(r.ok)
        self.assertEqual(len(self.lib.find_loans("")), 1)

    # --- borrowers
    def test_create_borrower(self):
        r = self.lib.create_borrower("Cy Gamma", "333224444", "3 C St", phone="555")
        self.assertTrue(r.ok)
        self.assertEqual(r.data["card_id"], "ID000003")
        cur = self.conn.cursor()
        cur.execute("SELECT Ssn FROM BORROWER WHERE Card_id='ID000003'")
        self.assertEqual(cur.fetchone()[0], "333-22-4444")
        dup = self.lib.create_borrower("Other Name", "333-22-4444", "x")
        self.assertFalse(dup.ok)
        self.assertIn("already has a library card", dup.message)

    def test_create_borrower_requires_fields(self):
        for args in [("", "444-44-4444", "a"), ("N", "", "a"), ("N", "444-44-4444", " "), ("N", "12", "a")]:
            self.assertFalse(self.lib.create_borrower(*args).ok, args)

    # --- fines
    def fine_row(self, loan_id):
        cur = self.conn.cursor()
        cur.execute("SELECT Fine_amt, Paid FROM FINES WHERE Loan_id=%s", (loan_id,))
        return cur.fetchone()

    def test_fine_returned_late(self):
        self.lib.checkout("0000000001", "ID000001", D0)
        self.lib.checkin([1], D0 + timedelta(days=14 + 10))
        self.assertEqual(self.fine_row(1), (Decimal("2.50"), 0))
        self.lib.refresh_fines(D0 + timedelta(days=100))          # returned: amount stays fixed
        self.assertEqual(self.fine_row(1)[0], Decimal("2.50"))

    def test_fine_on_time_has_no_row(self):
        self.lib.checkout("0000000001", "ID000001", D0)
        self.lib.checkin([1], D0 + timedelta(days=14))
        self.assertIsNone(self.fine_row(1))

    def test_fine_still_out_estimate_updates(self):
        self.lib.checkout("0000000001", "ID000001", D0)
        r = self.lib.refresh_fines(D0 + timedelta(days=14 + 4))
        self.assertEqual(r.data, {"created": 1, "updated": 0})
        self.assertEqual(self.fine_row(1)[0], Decimal("1.00"))
        r = self.lib.refresh_fines(D0 + timedelta(days=14 + 4))   # idempotent
        self.assertEqual(r.data, {"created": 0, "updated": 0})
        r = self.lib.refresh_fines(D0 + timedelta(days=14 + 8))
        self.assertEqual(r.data, {"created": 0, "updated": 1})
        self.assertEqual(self.fine_row(1)[0], Decimal("2.00"))

    def test_pay_rules(self):
        self.lib.checkout("0000000001", "ID000001", D0)
        self.lib.checkout("0000000002", "ID000001", D0)
        late = D0 + timedelta(days=14 + 4)
        self.lib.checkin([1], late)                                # fine $1.00, loan 2 still out
        self.lib.refresh_fines(late)
        r = self.lib.pay_fines("ID000001", as_of=late)             # loan 2 estimate unpaid & out
        self.assertFalse(r.ok)
        self.assertIn("still out", r.message)
        self.lib.checkin([2], late)                                # both returned: $1.00 + $1.00
        self.assertFalse(self.lib.pay_fines("ID000001", amount="1.00", as_of=late).ok)   # partial
        r = self.lib.pay_fines("ID000001", amount="2.00", as_of=late)
        self.assertTrue(r.ok, r.message)
        self.assertEqual(r.data["amount"], Decimal("2.00"))
        self.assertEqual(self.fine_row(1)[1], 1)
        self.assertFalse(self.lib.pay_fines("ID000001", as_of=late).ok)    # nothing left
        self.assertTrue(self.lib.checkout("0000000003", "ID000001", late))  # block lifted
        self.lib.refresh_fines(late + timedelta(days=60))                  # paid rows untouched
        self.assertEqual(self.fine_row(1), (Decimal("1.00"), 1))

    def test_list_fines_grouping_and_paid_filter(self):
        for isbn, card in (("0000000001", "ID000001"), ("0000000002", "ID000001"), ("0000000003", "ID000002")):
            self.lib.checkout(isbn, card, D0)
        late = D0 + timedelta(days=14 + 4)
        self.lib.checkin([1, 2, 3], late)
        rows = self.lib.list_fines(as_of=late)
        self.assertEqual([(r["card_id"], r["total"]) for r in rows],
                         [("ID000001", Decimal("2.00")), ("ID000002", Decimal("1.00"))])
        self.lib.pay_fines("ID000002", as_of=late)
        self.assertEqual([r["card_id"] for r in self.lib.list_fines(as_of=late)], ["ID000001"])
        self.assertEqual(len(self.lib.list_fines(include_paid=True, as_of=late)), 2)


if __name__ == "__main__":
    unittest.main()
