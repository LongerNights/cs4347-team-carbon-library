"""Interactive librarian console for the Library Management System (M2).

    python cli.py [--as-of YYYY-MM-DD]

--as-of overrides "today" for loans/fines (useful to demo late books).
"""
import getpass
import os
import sys
from datetime import date

import mysql.connector

from library import Library, db


def table(rows, cols, widths=None):
    if not rows:
        print("  (no results)")
        return
    widths = widths or {}
    w = {c: min(widths.get(c, 60), max(len(c), *(len(str(r[c])) for r in rows))) for c in cols}
    print("  " + "  ".join(c.upper().ljust(w[c]) for c in cols))
    for r in rows:
        print("  " + "  ".join(str(r[c])[: w[c]].ljust(w[c]) for c in cols))


def ask(prompt):
    return input(prompt).strip()


def do_search(lib, as_of):
    q = ask("Search (ISBN / title / author, substring): ")
    rows = lib.search(q)
    table(rows, ["isbn", "title", "authors", "status"], {"title": 45, "authors": 45})
    print(f"  {len(rows)} result(s)" + (" (limit 200)" if len(rows) == 200 else ""))


def do_checkout(lib, as_of):
    print(lib.checkout(ask("ISBN: "), ask("Borrower card id: "), as_of).message)


def do_checkin(lib, as_of):
    q = ask("Find loans by ISBN / card id / borrower name (blank = all out): ")
    loans = lib.find_loans(q)
    if not loans:
        print("  (no active loans match)")
        return
    for i, l in enumerate(loans[:50], 1):
        print(f"  {i:>2}. loan {l['loan_id']}  {l['isbn']}  {l['title'][:35]:<35}  "
              f"{l['card_id']} {l['borrower'][:20]:<20} due {l['due_date']}")
    sel = ask("Numbers to check in (1-3, e.g. 1,3; blank = cancel): ")
    if not sel:
        return
    try:
        ids = [loans[int(x) - 1]["loan_id"] for x in sel.replace(" ", "").split(",")]
    except (ValueError, IndexError):
        print("Invalid selection.")
        return
    print(lib.checkin(ids, as_of).message)


def do_new_borrower(lib, as_of):
    r = lib.create_borrower(ask("Full name: "), ask("SSN (###-##-####): "), ask("Address: "),
                            ask("Phone (optional): "), ask("Email (optional): "))
    print(r.message)


def do_refresh(lib, as_of):
    print(lib.refresh_fines(as_of).message)


def do_fines(lib, as_of):
    paid = ask("Include paid fines? [y/N]: ").lower() == "y"
    rows = lib.list_fines(include_paid=paid, as_of=as_of)
    table(rows, ["card_id", "borrower", "total", "unpaid", "loans", "still_out"])
    card = ask("Card id for per-loan detail (blank = skip): ")
    if card:
        table(lib.fine_details(card, include_paid=paid),
              ["loan_id", "isbn", "title", "due_date", "date_in", "fine_amt", "paid"], {"title": 35})


def do_pay(lib, as_of):
    card = ask("Card id paying fines: ")
    owed = [r for r in lib.list_fines(card_id=card, as_of=as_of)]
    if owed:
        print(f"  {owed[0]['borrower']} owes ${owed[0]['unpaid']} (must be paid in full).")
    amt = ask("Amount tendered (blank = pay full balance): ")
    print(lib.pay_fines(card, amt or None, as_of).message)


MENU = [
    ("Search books", do_search),
    ("Check out a book", do_checkout),
    ("Check in book(s)", do_checkin),
    ("Create borrower", do_new_borrower),
    ("Refresh fines (daily batch)", do_refresh),
    ("View fines by borrower", do_fines),
    ("Pay fines", do_pay),
]


def connect():
    try:
        return db.connect()
    except mysql.connector.Error as e:
        if getattr(e, "errno", None) == 1045 and "LIBRARY_DB_PASSWORD" not in os.environ:
            return db.connect(password=getpass.getpass("MySQL password: "))
        raise


def main():
    as_of = None
    if "--as-of" in sys.argv:
        as_of = date.fromisoformat(sys.argv[sys.argv.index("--as-of") + 1])
    conn = connect()
    lib = Library(conn)
    print(f"Library Management System - today is {as_of or date.today()}")
    while True:
        print()
        for i, (name, _) in enumerate(MENU, 1):
            print(f"  {i}. {name}")
        print("  0. Quit")
        c = ask("> ")
        if c == "0":
            break
        if c.isdigit() and 1 <= int(c) <= len(MENU):
            try:
                MENU[int(c) - 1][1](lib, as_of)
            except (KeyboardInterrupt, EOFError):
                print()
            except Exception as e:  # keep the console alive on unexpected errors
                print(f"Error: {e}")
        else:
            print("Unknown option.")
    conn.close()


if __name__ == "__main__":
    main()
