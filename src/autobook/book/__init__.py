"""The ledger package: every read from and write to the ledger (ch.5 section 5.3).

The only package that imports `beancount` (AGENTS.md). `reader` loads the ledger
and emits the `coa` and `corpus` contracts; `identity` computes an entry's content
hash. The other modules are stubs from the GnuCash design (applier, assertions,
exporter, readback, session, undo) and are not extended.
"""
