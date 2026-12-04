# testenv — the throwaway test environment

Book-process tests need the GnuCash bindings, and paperless tests need a running
paperless-ngx. Neither belongs on a developer's machine or near a real book, so they
run here: a Docker Compose stack with pinned versions, synthetic data only, on an
internal network with no host ports and no outbound access.

| Service | What | Pinned |
|---|---|---|
| `book` | Ubuntu 26.04 with the GnuCash bindings, pytest, `psql` and Autobook's `[project].dependencies` (a venv built from the tree's `pyproject.toml`); tests run here, with the source mounted read-only at `/src` | GnuCash 5.14 (`1:5.14-1build1`), Python 3.14 |
| `bookdb` | PostgreSQL for GnuCash's SQL backend, on port **5433** (a non-default port, like a NAS) | PostgreSQL 17 |
| `paperless` + `redis` + `paperlessdb` | paperless-ngx with its own PostgreSQL, OCR off (the seeded PDFs have a text layer) | paperless-ngx 3.3.0 (the reference deployment's version) |
| `seed` | one-shot: creates paperless's document types, custom fields, correspondents, a restricted `autobook` user (granted view on the statement, bill and credit-note types) and a synthetic set of documents; writes the API tokens for the tests | — |

All images are pinned by digest, so a local run, CI (`.github/workflows/testenv.yml`) and
the PDCA driver test against the same bits.

## Use

```bash
testenv/run up           # build, start, seed (about a minute from cold)
testenv/run test         # pytest -m "applier or live_paperless" in the book container
testenv/run test -k pg   # any pytest arguments; the marker filter stays unless you pass -m
testenv/run shell        # a shell in the book container
testenv/run down         # delete everything, volumes included
```

`nox -s applier` and `nox -s live` call the same commands. `AUTOBOOK_TESTENV_PROJECT`
names the compose project, so several copies can run side by side (the PDCA lanes do);
`AUTOBOOK_SRC` picks the source tree mounted at `/src` (the driver passes its worktree)
and the `pyproject.toml` the `book` image installs dependencies from; each project builds
its own image, so `testenv/run up` after a dependency change rebuilds only that layer.

## Rules

- **Synthetic only.** Book tests build their own books (`tests/book/synthetic_book.py`)
  — a temporary XML file, or a fresh PostgreSQL database per test. The seed's documents
  are generated text. No real statement, memo, IBAN, document, correspondent name or book
  ever goes into this stack, and nothing here is copied out of a real one.
- **Never mount a real book**, nor a restored copy of one. Those stay with a human,
  attended (AGENTS.md).
- **Disposable.** Databases and paperless's data live in tmpfs; `down` removes the rest.

## What the environment showed about these versions

Checked by the tests in `tests/book/` and `tests/live/`, so a version bump that changes
any of it turns them red.

**GnuCash 5.14**
- `SessionOpenMode` exists; the bindings expose no `GncNumeric.from_double`, and
  `GncNumeric(0.5)` silently converts a float — integer cents are the only safe input.
- On the XML backend, a committed transaction that was never `save()`d is gone after
  `session.end()`; with `save()` it persists.
- A PostgreSQL URI with a port works (`postgres://user:pass@host:5433/db`), but the
  database must **already exist** — `SESSION_NEW_STORE` does not create it.
- A second `SESSION_NORMAL_OPEN` fails with `ERR_BACKEND_LOCKED`; `SESSION_READ_ONLY`
  ignores the lock and reads the last saved state.
- The **account separator is a user preference outside the book** (a headless session
  uses `.`; many desktops use `:`). Never build or parse account paths with a hard-coded
  separator — walk the components.
- On Ubuntu the bindings need the full `gnucash` package: the engine libraries
  (`libgnc-engine`, `libgnc-app-utils`) are not in `python3-gnucash`.

**paperless-ngx 3.3.0**
- The REST API needs a JSON `Accept` header with a version; the environment pins
  `application/json; version=10`. The API root serves HTML (406 for JSON).
- In API v10 a task's status is lower case (`success`) and the new document is in
  `result_data.document_id` / `related_document_ids`.
- `original_checksum` is **SHA-256** of the original file: a real integrity check.
- Duplicates are accepted by default (two documents, one checksum).
- `custom_field_query=["Betrag","exact","EUR59.00"]` finds monetary amounts.
- Document history names the human actor of a change.
- A non-admin user sees only documents it is granted — **plus every document with no
  owner**. Limiting a user to statements and bills needs every other document owned.
- The same holds for **document types** (and correspondents): a restricted user finds a
  type by name only if it owns it, nobody does, or it is granted, even though its
  documents carry the type's ID. The seed grants `autobook` view on `Kontoauszug`,
  `Rechnung` and `Gutschrift`. Custom fields are visible with the model permission.
- `custom_field_query=["Rechnungsdatum","range",["2026-01-01","2026-01-09"]]` queries a
  date custom field, both ends included (the D0 date-field spike).
- The document list honours `?fields=…`: only the named keys come back. Without it the
  list carries `content`, `title`, `notes` and more.
- `next` is an absolute URL on the origin the request was made to.
- `document_type__id__none=…` keeps the documents that have no type. This was tried by
  hand through the real view with the `autobook` token: one bill's type was set to none
  inside a transaction that was then rolled back, and the count went from 1 to 2. The
  seed has no such document, so no test here shows it.
- `/history/` ignores `?fields=`: every entry carries `changes`, the old and new values,
  which can include a title or the content.
- **Document history needs two things**: the `auditlog.view_logentry` permission **and**
  a document that is unowned or owned by the requesting user (or a superuser). A
  view-only user that does not own the bills gets 403 `Insufficient permissions`, with
  the permission granted too (tried by hand). With `PAPERLESS_AUDIT_LOG_ENABLED` off the
  answer is 400 `Audit log is disabled` (read in the 3.3.0 source; the environment keeps
  it on).
  Proposal 0002 §5.2 and this rule conflict; open as #146.

Not yet covered here: scheduled-transaction definitions (the bindings expose no usable
API to create them; #35 brings them), document versions, and the document-link binding.
