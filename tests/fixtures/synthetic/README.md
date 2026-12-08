# Synthetic fixtures

Everything under this directory is **invented**. Every merchant name, memo,
account name and amount is made up for the tests.

The rule, from AGENTS.md ("Never collect or commit transactions"):

- no real statement, memo, IBAN, document or correspondent name;
- nothing derived from one, not even after normalising it;
- amounts are integer cents, never floats.

This is the one path `.gitignore` un-ignores for data-shaped files. If a fixture
here looks like it came from a real statement, it does not belong here.

## Contents

| File | What it is |
|------|------------|
| `corpus_builder.py` | `build_corpus(seed)` returns a `corpus` contract object. The same seed gives an equal corpus; a different seed gives a different one. It holds near-duplicate memos and exactly one novel merchant, on the latest date. |
| `ofx_builder.py` | `ofx(...)` builds a synthetic OFX 1.0.2 statement file from `Stmt` and `Txn` records (bank or card, closed or unclosed tags, a time of day, a sub-cent amount, correction markers, a truncated file). Standard library only, so a test builds a file whether or not the parser exists. `tests/test_ofx.py` and `tests/test_admission.py` use it. |
| `ledger.beancount` | A synthetic Beancount ledger with renamed roots (`Aktiva`, `Passiva`, `Eigenkapital`, `Einnahmen`, `Ausgaben`), a closed account, and entries that are not corpus rows (a transfer between source accounts, a `!` entry, a split, one that touches no source account). |
| `coa.json` | The `coa` contract document (version 2) the reader emits for `ledger.beancount`: 7 accounts, paths as component lists. |
| `corpus.json` | The `corpus` contract document the reader emits for `ledger.beancount`, with `Aktiva:Girokonto` and `Aktiva:Zweitkonto` as source accounts: 3 rows. |

`tests/ledger/test_reader.py` compares the reader's output for `ledger.beancount` with
`coa.json` and `corpus.json`, so the three stay in step.
