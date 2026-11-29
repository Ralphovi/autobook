---
created: 29.11.2026 18:00
type: adr
status: Proposed
tags:
  - adr
  - governance
  - licensing
---
# 0007. The dependency-licence check covers the whole runtime closure, with reviewed exceptions

## Context

ADR-0005 relicensed Autobook as GPL-2.0-or-later so that it can import Beancount, which is
GPL-2.0-only, and required that "a library that Autobook imports MUST be under a licence
compatible with GPLv2", checked by the gate. It checked Beancount's own licence only.

Beancount does not stand alone. Checked on Beancount 3.2.3 in a fresh virtual
environment:

- Beancount requires `regex`, whose metadata declares `Apache-2.0 AND CNRI-Python`: the
  part derived from CPython's `re` is under CNRI's Python 1.6 licence, the rest under
  Apache-2.0. `beancount.core.account` and the parser import it, so every ledger load runs
  it.
- Beancount requires `python-dateutil`, and dateutil 4.0 requires `tzdata`, which declares
  `Apache-2.0`. It is time-zone data, not code, and Beancount's loader never imports
  dateutil; only Beancount's command-line scripts do.

On the FSF's reading, Apache-2.0 is not compatible with GPLv2. So a check that holds every
installed distribution to ADR-0005's rule fails the day Autobook first depends on
Beancount. The combination of Beancount and `regex` exists, and is Beancount's, whether or
not Autobook does: every program that imports Beancount, Fava and beangulp included, runs
`regex` in the same process.

The metadata itself is uneven. scipy, which scikit-learn requires, declares only the
generic "BSD License" classifier, which does not say which BSD; its licence file says
BSD-3-Clause, and its wheels bundle runtime libraries under BSD variants and
`GPL-3.0-or-later WITH GCC-exception-3.1`.

Three ways to check were weighed: hold every installed distribution to the rule with no
exceptions, which blocks proposal 0005 until Beancount drops `regex`; check Autobook's
direct dependencies only, which lets a bad indirect dependency through without a word; or
check every installed distribution and let a reviewed, pinned exception stand where the
rule's purpose is not at stake.

This is the project's reading of the licences, not legal advice.

## Decision

### 1. The check covers every installed runtime distribution

`nox -s licences`, part of `nox -s gate`, installs Autobook without extras into a fresh
virtual environment and judges every distribution in it. It reads the `License-Expression`
field first, then a `License` field that is a well-formed SPDX expression, then the trove
classifiers. It evaluates the expression over an allowlist of GPLv2-compatible
identifiers. An identifier it does not recognise, or an unknown licence exception after
`WITH`, makes the expression unreadable rather than false, so a misspelt identifier
cannot pass behind an OR. A distribution whose licence cannot be read fails, as does one
that reads as incompatible.

### 2. ADR-0005's rule applies to what Autobook imports; a reviewed exception covers the rest

ADR-0005's rule stands for every library Autobook's own code imports: that one MUST be
compatible with GPLv2, and no exception may be written for it. A distribution that only an
allowed dependency requires, and that Autobook neither imports nor distributes, is that
dependency's own combination. It MAY stand as an exception in the `[tool.autobook]`
`licence-exceptions` table in `pyproject.toml`, which records:

- the distribution and the exact licence declaration its metadata states (or its sha256,
  for a long one). Where the classifiers are judged, the `License` field is part of the
  declaration, so licence text that changes behind an unchanged classifier is caught;
- which dependency requires it;
- the licence a human verified, and why the exception is acceptable.

An exception also covers metadata that the checker cannot read but a human has verified
from the licence file, as for scipy.

The check fails when an exception's declaration changes, when the distribution it covers
passes on its own, when that distribution is no longer installed, when the dependency
the exception names as requiring it no longer does, or when Autobook lists
it in `[project].dependencies` or imports it from `src/`: ADR-0005's rule then applies
with no exception. An exception is
therefore always one that someone reviewed against what is installed. `regex` and
`tzdata` are added in the pull request that first declares `beancount` (build order B0).

### 3. The allowlist is narrower than ADR-0005's wording

ADR-0005 listed "LGPL" as compatible. LGPL-3.0 can be converted to GPLv3 only, not to
GPLv2, so it is incompatible with Beancount's GPL-2.0-only. The allowlist holds LGPL-2.0
and LGPL-2.1, not LGPL-3.0. MPL-2.0 is left out too: it is compatible only without its
"Incompatible With Secondary Licenses" notice, which metadata does not state. Either can
still be accepted for an indirect dependency by an exception.

## Consequences

- The gate enforces the licence rule mechanically from now on, as ADR-0005 asked.
- Adding Beancount needs two exceptions, `regex` and `tzdata`, reviewed in the pull request
  that adds it. That pull request is where the reasoning above is applied to what pip
  actually installs.
- A dependency bump that changes a licence declaration fails the gate until a human looks
  at it. That is deliberate, and it costs a review now and then.
- The check reads metadata only. A wheel that bundles binaries under licences its
  metadata does not name is caught only where a human reads the licence file, as for
  scipy.
- It runs on Linux, the one platform Autobook supports (its writer needs `renameat2`);
  wheels for other platforms can state other licence text and are not pinned.
- Whether the dependency an exception names still requires the excepted one is read from
  its requirement names, without evaluating environment markers; the pinned declaration,
  not that check, is what keeps an exception honest.
- It runs per supported interpreter: the gate on its own, CI's test matrix on each. A dependency required only on another
  platform, by an environment marker, is not seen. Where a supported interpreter resolves
  a different release (scipy 1.17.1 on Python 3.11), each declaration is reviewed and
  pinned; an exception may list several.
- If Beancount ever drops `regex`, or `regex` changes licence, the exception fails as
  stale or as drifted, and is removed.
