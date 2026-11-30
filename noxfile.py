"""Single-sourced gate definitions for Autobook.

`nox -s gate` is THE gate. CI runs it, `nox` runs it locally, and the PDCA
harness (Ralphovi/autobook-pdca) delegates to it through `engine/nox.sh` rather
than re-declaring any of it. If a check is not here, it is not a gate.

Three properties are deliberate:

1. **The default sessions never see GnuCash.** Every session below runs in a
   clean virtualenv; GnuCash appears only in the test environment's `book`
   image, for the GnuCash-era tests that remain until the one-off conversion of
   a GnuCash book (proposal 0005 §14, build order B1) is done. The `applier`
   session runs them; it keeps its name because the PDCA harness and the
   `testenv` workflow use it. See AGENTS.md.

2. **Every runtime dependency's licence is checked** (`licences`): in a fresh
   virtualenv holding Autobook and its runtime dependencies only, every
   distribution must declare a licence compatible with GPLv2, or be a reviewed
   exception in `pyproject.toml` (ADR-0005, ADR-0007).

3. **Missing external tools warn and skip; they never silently pass.** A skipped
   step prints why. Never report a skipped step as having run.
"""

from __future__ import annotations

import shutil
import sys

import nox

nox.options.sessions = ["gate"]
nox.options.reuse_existing_virtualenvs = True

# The supported interpreter range, and the CI test matrix.
PYTHONS = ["3.11", "3.12", "3.13", "3.14"]

# The interpreter running nox, e.g. "3.14". The tool sessions below use `None`
# (meaning "whatever nox itself runs on") rather than a pinned version, and the
# gate tests on THIS interpreter.
#
# Pinning a version here would be worse than it looks: on a machine that happens
# not to have it, every affected session is SKIPPED and nox still exits 0 — the
# gate goes green having checked nothing. A gate that cannot fail is worse than
# no gate. CI pins the version it wants with actions/setup-python, and fans the
# test suite across the full matrix in a separate job.
CURRENT_PYTHON = f"{sys.version_info.major}.{sys.version_info.minor}"

LINT_DEPS = ["ruff==0.14.2"]
# Fava is a test-only tool (B0 spike 4: what Fava does when the owned file is
# replaced under it). It is not a runtime dependency, so the licence check never
# sees it, and the test environment's image does not have it: its test module
# skips itself there (AGENTS.md, "Dependencies and licence").
FAVA = "fava>=1.30,<2"
TYPE_DEPS = ["mypy==1.18.2", "pytest>=8", FAVA]
TEST_DEPS = ["pytest>=8", "pytest-cov>=5", FAVA]

SOURCES = ("src", "tests", "tools", "noxfile.py")


@nox.session(python=None)
def fmt(session: nox.Session) -> None:
    """Check formatting. Pass `-- --fix` to rewrite instead of reporting."""
    session.install(*LINT_DEPS)
    if "--fix" in session.posargs:
        session.run("ruff", "format", *SOURCES)
        session.run("ruff", "check", "--fix", *SOURCES)
    else:
        session.run("ruff", "format", "--check", "--diff", *SOURCES)


@nox.session(python=None)
def lint(session: nox.Session) -> None:
    """Lint with ruff, warnings denied."""
    session.install(*LINT_DEPS)
    session.run("ruff", "check", *SOURCES)


@nox.session(python=None)
def types(session: nox.Session) -> None:
    """Type-check with mypy in strict mode."""
    session.install(*TYPE_DEPS)
    session.install("-e", ".")
    session.run("mypy")


@nox.session(python=PYTHONS)
def test(session: nox.Session) -> None:
    """Run the test suite. Excludes book-process and live-paperless tests — they run
    in the test environment (`nox -s applier`, `nox -s live`)."""
    session.install(*TEST_DEPS)
    session.install("-e", ".")
    session.run("pytest", "-m", "not applier and not live_paperless", *session.posargs)


@nox.session(python=None, venv_backend="none")
def typos(session: nox.Session) -> None:
    """Spell-check prose, identifiers, and comments."""
    if shutil.which("typos") is None:
        session.warn(
            "SKIPPED: `typos` is not installed. Install it "
            "(cargo install typos-cli --locked, or your distro's package) "
            "for parity with CI, which always runs it."
        )
        return
    session.run("typos", external=True)


@nox.session(python=PYTHONS, reuse_venv=False)
def licences(session: nox.Session) -> None:
    """Check the licence of every runtime dependency (ADR-0005, ADR-0007).

    The venv is created afresh each run and gets `.` without extras, so it holds
    exactly the runtime closure (plus pip): a reused venv could still hold a
    dependency that has since been dropped, or miss one's new version. Parametrized
    like `test`, because each interpreter can resolve different releases; the gate
    runs the current one and CI's matrix runs each.
    """
    session.run("python", "-I", "-m", "unittest", "discover", "-s", "tools/licences", "-q")
    session.install(".")
    session.run(
        "python", "-I", "tools/licences/check_licences.py", "--pyproject", "pyproject.toml"
    )


@nox.session(python=None, venv_backend="none")
def docs(session: nox.Session) -> None:
    """Lint the design documentation: front-matter, structure, internal links.

    Also runs the docs-check checkers and their tests (.github/docs-check/), so the gate
    catches what the required `docs-check` job does. That job keeps running the base
    commit's copy of each checker; here the working tree's copy runs.
    """
    session.run("python3", "docs/tools/lint_docs.py", external=True)
    session.run(
        "python3", "-I", "-m", "unittest", "discover", "-s", ".github/docs-check", external=True
    )
    session.run("python3", "-I", ".github/docs-check/docs_links.py", external=True)
    session.run("python3", "-I", ".github/docs-check/adr_index.py", external=True)


def _testenv(session: nox.Session, marker: str) -> None:
    """Run tests marked ``marker`` inside the throwaway test environment (testenv/).

    Synthetic data only: the stack builds its own books and seeds its own paperless-ngx,
    on an internal network with no host ports. `testenv/run down` throws it away.
    """
    if shutil.which("docker") is None:
        session.error(
            "SKIPPED is not an option here: these tests need Docker (testenv/README.md)."
        )
    session.run("testenv/run", "up", external=True)
    session.run("testenv/run", "test", "-m", marker, *session.posargs, external=True)


@nox.session(python=None, venv_backend="none")
def applier(session: nox.Session) -> None:
    """Book-process tests (GnuCash 5.14 bindings), in the test environment.

    The name predates the exporter: it runs every test marked `applier`, which covers
    the whole book process — the read-only exporter and the applier. They run against
    synthetic books the tests build, never against a real one; a real book stays a
    human-only, restored-copy activity (AGENTS.md).
    """
    _testenv(session, "applier")


@nox.session(python=None, venv_backend="none")
def live(session: nox.Session) -> None:
    """Tests against a live paperless-ngx (3.3.0), in the test environment."""
    _testenv(session, "live_paperless")


@nox.session(python=None, venv_backend="none")
def gate(session: nox.Session) -> None:
    """THE gate. Everything CI requires, in one command.

    Two deliberate exclusions:

    - `applier` — CI has no GnuCash, and a gate that cannot run in CI is not a
      gate.
    - the other interpreters — the gate tests on the one running nox, so it stays
      fast enough to run before every push. CI fans `test` across the full
      PYTHONS matrix in a separate job; that matrix is a required check too, it
      is just not part of this command.
    """
    # `test` is parametrized over PYTHONS, so its sessions are named `test-3.11`,
    # `test-3.12`, … — notify() needs the exact name, not "test". Running on an
    # interpreter outside PYTHONS is a real state (a new release lands before we
    # support it); say so rather than notifying a session that does not exist,
    # which nox reports as an obscure KeyError.
    if CURRENT_PYTHON not in PYTHONS:
        session.error(
            f"nox is running on Python {CURRENT_PYTHON}, which is outside the "
            f"supported range {PYTHONS[0]} to {PYTHONS[-1]}. Run nox on a supported "
            f"interpreter, or add {CURRENT_PYTHON} to PYTHONS in noxfile.py and "
            "to requires-python in pyproject.toml once it is genuinely supported."
        )
    for name in (
        "fmt",
        "lint",
        "types",
        f"test-{CURRENT_PYTHON}",
        f"licences-{CURRENT_PYTHON}",
        "typos",
        "docs",
    ):
        session.notify(name)
