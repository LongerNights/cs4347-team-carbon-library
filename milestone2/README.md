# CS-4347 Library Management System - Milestone 2

Host application logic (Python + MySQL) for the library database. Milestone 3 will put a GUI on top of the `Library` class; for now there is a console menu (`cli.py`) and an automated tests.

## Requirements

- Python 3.10+ (developed on 3.10.6)
- MySQL Server 8.x (developed on MySQL 8.0)
- One third-party module: `mysql-connector-python` (`pip install -r requirements.txt`)

## Build / run

1. Install the dependency: `pip install -r requirements.txt`
2. Set connection settings (environment variables; defaults in brackets):
   `LIBRARY_DB_HOST` [localhost], `LIBRARY_DB_PORT` [3306], `LIBRARY_DB_USER` [root],
   `LIBRARY_DB_PASSWORD` [empty; prompted if omitted], `LIBRARY_DB_NAME` [library]
   PowerShell example: `$env:LIBRARY_DB_PASSWORD = "your-password"`
3. Create the schema and load the data (books, authors, book_authors, borrowers): `python setup_db.py`
   (`--no-data` for an empty schema). No `local_infile` setting is needed.
4. Run the console app: `python cli.py` (optionally `--as-of 2026-01-15` to pretend today is that date, handy for demonstrating late fines).
5. Run the tests (creates and drops a scratch database `library_m2_test`): `python -m unittest discover -s tests -v`

## Files

| File | Purpose |
|---|---|
| `library/library.py` | All business logic (class `Library`) |
| `library/db.py` | MySQL connection helper |
| `cli.py` | Interactive librarian console |
| `setup_db.py`, `schema.sql`, `data/*.csv` | Schema + data loading (M1 schema; M2 only adds two indexes) |
| `tests/test_library.py` | Integration tests |

## API summary (`Library(conn)`)

Mutating methods return `Result(ok, message, data)`; `message` is user-ready. Methods that depend on today's date accept an optional `as_of` date.

| Method | Behaviour |
|---|---|
| `search(query)` | One text box. Case-insensitive substring match on ISBN-10/13, title and author names; space-separated words are ANDed. Returns ISBN, title, authors (comma list), status IN/OUT. A full ISBN returns at most one book. |
| `checkout(isbn, card_id)` | Fails if: borrower/book unknown, book already out (by anyone), borrower has 3 active loans, or borrower has an unpaid fine. Due date = checkout date + 14 days. |
| `find_loans(query)` / `checkin(loan_ids)` | Locate active loans by ISBN, card id and/or name substring; check in 1-3 selected loans atomically (all or none). Late returns record a fine immediately. |
| `create_borrower(name, ssn, address, phone=, email=)` | Name, SSN, address required. Card id auto-generated as `ID` + next 6-digit number (matches `ID000001`). SSN normalised to `###-##-####`; duplicate SSN rejected with a message (also enforced by a UNIQUE key). |
| `refresh_fines()` | The daily batch job. For each late loan: returned -> (date_in - due_date) x $0.25; still out -> (today - due_date) x $0.25. Creates missing FINES rows, updates unpaid rows only when the amount changed, never touches paid rows. |
| `list_fines(include_paid=False)` / `fine_details(card_id)` | Fines grouped by card id with SUM(fine_amt). Paid fines hidden by default. |
| `pay_fines(card_id, amount=None)` | Pays the borrower's entire unpaid balance. Rejected if any fined book is still out, or if `amount` is not exactly the balance (no partial payments). |

## Design notes / assumptions

- `FINES.Fine_amt` is `DECIMAL(10,2)` and `Paid` is `BOOLEAN`; money is handled with Python `Decimal`.
- "Unpaid fine blocks checkout" counts estimated fines on overdue books too: checkout refreshes the borrower's fines first.
- A fine row exists only for loans that are actually late (more than 0 days).
- Checkout and check-in run in transactions with row locks (`SELECT ... FOR UPDATE`) so concurrent sessions cannot exceed the loan limit or double-lend a book.
- Searching matches case-insensitively via the `utf8mb4_unicode_ci` collation; `%` and `_` typed by the user are treated literally.
- Schema changes versus M1: only indexes on `BOOK_LOANS` (backwards compatible).
