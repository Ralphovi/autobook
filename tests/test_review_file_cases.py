"""The cases of the review-file specification and the tests that cover them stay together.

*Conformance* of ``docs/design/specs/review-file/v1.md`` holds the cases;
``review_file_cases.py`` says for every part of each which test covers it, or why none
does. :func:`failures` compares the two. It reads no test: whether a named test does cover
its part is judged when the name is written.
"""

from __future__ import annotations

import re
import subprocess
import sys
from collections.abc import Mapping, Set
from pathlib import Path

import pytest

from tests.review_file_cases import (
    CASES,
    COPY_HELD,
    NEVER_LOOKED_UP,
    NO_ISSUE,
    PENDING_SKIP,
    PRE_MARK,
    REASSERT,
    STORED_GATE,
    TO_FILE,
    TRADE_COMMENT,
    TRADE_NONE,
    Defect,
    Unbuilt,
    Untested,
)

TESTS = Path(__file__).parent
SPEC = TESTS.parent / "docs" / "design" / "specs" / "review-file" / "v1.md"

# The parts that wait for an issue, by case: what each issue lets be tested once it is built.
Waiting = Mapping[str, Mapping[str, Set[str]]]
# The parts that the code contradicts, by defect and case.
Contradicted = Mapping[Defect, Mapping[str, Set[str]]]

# A part is `unbuilt` only if it stands here, and every part that stands here is `unbuilt`.
# So the reason cannot stand in for a test that could be written, also not in a case of which
# another part does wait. The previous split (C352 to C357, and C353 in C331) has no issue.
WAITING: Waiting = {
    "#38": {
        "C32": {"`apply` queues the row while the copy exists"},
        "C48": {"`resolve --reject` records the rejection"},
        "C117": {"`apply --from` reads the same confirm"},
        "C124": {"`apply` then queues that row"},
        "C152": {"the next `apply` returns both rows to `pending`"},
        "C189": {"`apply --from` records the same and writes no entry for it"},
        "C206": {"`apply --from` F7 books the match"},
        "C227": {
            "`apply --from` while a file changes: recorded, then exit 4",
            "the same command again: exit 3; without the row: booked",
            "`apply --from` with no change: booked; again: exit 3",
        },
        "C234": {"`apply` then queues the row and books nothing"},
        "C246": {
            "K booked, the next `propose`: the row back, a new revision, K's line `-`",
            "its offer `no_chosen_match`, `held_match` K's line with `search`",
        },
        "C247": {
            "the row back `?`, a new revision, X's line alone, `-`; `full`, null",
            "as written: nothing recorded",
            "`m` on X: a `chosen` match",
            "`2c3d4e` back: its entry offered under `no_create`",
        },
        "C248": {
            "`?`, the booked destination, no comment, `no_chosen_match`, `[]`",
            "no line for V, and nothing of its account in `shown`",
            "`a` as written: a reapproval",
            "the new account typed over, `a`: exit 5",
        },
        "C249": {
            "F1 changed between the checks, a journal there: exit 4",
            "the same with `--check`: exit 5",
        },
        "C252": {
            "listed, `?`, with the booked destination, no comment and no line",
            "`no_chosen_match`, `[]`, its source in `shown.exact`, empty",
            "`a`: a reapproval",
        },
        "C253": {
            "`?` with the booked destination, one `FX gate:` comment, recorded too",
            "both lines `-`, V's an `e` with its comment; in `shown`; `no_chosen_match`",
            "`a`: a reapproval",
        },
        "C254": {
            "`?` with the booked destination, one `FX gate:` comment, recorded too; `full`",
            "`a`: exit 5",
            "`s` or `?`: nothing recorded",
            "without a candidate: listed all the same, `no_chosen_match`",
        },
    },
    "#41": {
        "C329": {
            "the hint below the method and above the queue reason",
            "no document content in the file, staging, the logs or an error",
        },
    },
    "#46": {
        "C236": {"the same with the version gate: exit 3"},
        "C250": {
            "a row line twice under another version: exit 5",
            "F1 as written under another version: exit 3",
            "C142's file under another version: exit 5",
            "the multi-currency account typed over: exit 5",
        },
    },
    "#127": {
        "C7": {"the create recorded, `matched_entry` cleared"},
        "C34": {
            "G without the `m`, `u` on N: withdrawn, N judged",
            "N is still judged after it",
            "H as written: the judgement unchanged",
            "H with its `m` cleared: the judgement kept",
            "J with that `u` cleared: the judgement ended",
        },
        "C36": {"`u` on an FX-held row: recorded, the status unchanged"},
        "C39": {"a second copy of the judged entry: one line, `-`"},
        "C70": {"the command finds it on the settlement screen"},
        "C73": {"the command finds it on the settlement screen"},
        "C77": {"the command finds that entry on the settlement screen"},
        "C79": {"`u` on the fee: recorded, the status unchanged"},
        "C80": {"`s` with `u` on the evidence: `skipped`, and recorded"},
        "C82": {"the command finds it on the settlement screen"},
        "C83": {"`u` recorded under the settlement account, the status unchanged"},
        "C99": {"`u` on a rule-excluded row: recorded, the status unchanged"},
        "C100": {"the judgement stays in its record, null in the new one"},
        "C101": {"the judgement stays in force"},
        "C102": {"the judgement is unchanged"},
        "C108": {"as written: the judgement covers P and F, in this record alone"},
        "C109": {"F's `u` cleared: it covers P only"},
        "C112": {"the judgement ends: `unrelated` null in both records"},
        "C151": {"C7's file again: nothing changes"},
        "C191": {
            "`u` on Z: a judgement, the row still `unverified`",
            "after each of the three the judgement covers Z",
        },
        "C192": {
            "`u` on that line: a judgement of T and its copy",
            "that one as written: the judgement unchanged",
        },
        "C193": {"`u` on F, the row's own entry, with `?` or `s`: exit 5"},
        "C194": {
            "the command finds both on the settlement screen",
            "`u` on D, the row's own entry: exit 5",
            "`u` on Z: a judgement, the row still `unverified`",
        },
        "C195": {
            "`u` on D there, `hand.bean` changed or not: exit 5",
            "`u` on Z there: a judgement, or exit 5 where that file changed",
            "U6 as written: the judgement moves to its record",
            "U7 with the `u` cleared: the judgement ends",
            "U6 again: judged again, or exit 5 where that file changed",
            "the review after that: `u` or `-` on Z accordingly",
        },
        "C196": {
            "F edited, U3 with `u` on Z: exit 5, in both variants",
            "that review with `u` on F' or on Z: exit 5, in both variants",
        },
        "C212": {
            "C192's file as written: exit 5",
            "after each accepted file the judgement still covers both",
            "the copy back, `u` on their line: exit 5",
        },
        "C213": {
            "after each of the four the judgement is unchanged",
            "T put back alone, the row rejected and proposed: `?`, `u` on the line",
        },
        "C214": {
            "`u` on the fee: the judgement covers T, its copy and the fee",
            "both deleted, as written: the judgement still covers all three",
            "both deleted, the fee's `u` cleared: it covers T and its copy",
        },
        "C229": {"C7's file after the edit, its account open or closed: exit 5"},
        "C239": {"a judgement in force writes that `u` and ends when it is cleared"},
        "C251": {
            "D has lost its `autobook-id`, U4 with `u` on D: exit 5",
            "Z edited too, U4 with `u` on Z: exit 5",
            "F edited, U3 with `u` on F: exit 5",
        },
    },
    NO_ISSUE: {
        "C331": {"C353"},
        "C352": {
            "`no_chosen_match`, no candidate line, both accounts in `shown`",
            "the two comments, `?` and `(split)`, the earlier parts unchanged",
            "parts that do not sum to the row's amount: the same",
        },
        "C353": {
            "as written: exit 5 at the row line",
            "with `a`: exit 5 at the row line",
            "with `s`: exit 5 at the row line",
        },
        "C354": {
            "`.1` corrected, `a`: an approved create",
            "`.2` corrected, `a`: `pending`, the edit kept",
            "then `a` in the next review: an approved create",
            "the row and its posting lines deleted: undecided",
        },
        "C355": {
            "`a`: an approved create of the split as proposed",
            "as written: undecided",
        },
        "C356": {
            "beside two entries: not shown, each on a line, `-`",
            "an account of it closed: not shown",
            "over a lost `search` match: not shown",
            "two postings in the source account by now: not shown",
            "each of the four as written: undecided, the match kept",
            "in a later review of the approved row: not shown",
            "that one as written: the approval withdrawn",
        },
        "C357": {
            "three amounts typed over, one sum: an approved create",
            "two, so that the sum changes: `pending`, the edit kept",
        },
    },
}

NONE_WAITS: Waiting = {}

# A part is a `defect` only if it stands here, and every part that stands here is that one.
# Called `untested` it would lose the sentence that says what is wrong and the issue, and the
# number below would stay the same. A part whose defect is fixed leaves with its test.
CONTRADICTED: Contradicted = {
    PRE_MARK: {
        "C44": {"as written, a `chosen` match: nothing recorded"},
        "C180": {
            "X edited, as written: nothing recorded",
            "X edited, `s`: nothing recorded",
        },
        "C187": {
            "U1 and U2 written: every candidate line `-`",
            "U2 as written: nothing recorded",
        },
        "C188": {
            "U5 written: both candidate lines `-`",
            "U5 as written: nothing recorded",
        },
        "C190": {
            "the copy removed: both lines `-`",
            "the copy removed, as written: nothing recorded",
        },
        "C191": {
            "the review after it: `-` on F's line",
            "it as written, or with `s`: nothing recorded",
        },
        "C199": {"M is Autobook's, the review then: its line `-`"},
        "C210": {"written: all three candidate lines `-`"},
    },
    REASSERT: {
        "C45": {
            "`m` on X: the `chosen` match approved again",
            "`m` on X and on M: both approved again",
        },
        "C189": {"`m` on M: a reapproval, in U5's record"},
        "C190": {"the copy removed, `m` on M: a reapproval"},
        "C191": {"it with `m` on F: a reapproval"},
        "C197": {"`m` on M: a fresh reapproval, in U1's record"},
        "C198": {"`m` on M: a reapproval"},
        "C199": {"M is Autobook's, `m` on it: a reapproval"},
        "C210": {"`m` on M: a reapproval"},
        "C211": {"the ID off the copy, `m` on M: a reapproval"},
    },
    NEVER_LOOKED_UP: {
        "C180": {"X edited, `m` on X: exit 5 under G2"},
        "C199": {"M edited, `m` on M in U1: exit 5 under G2"},
    },
    PENDING_SKIP: {
        "C228": {
            "`pending`, `s`: `skipped`, the match cleared",
            "the claim gone before the review, `s`: the match cleared too",
        },
    },
    COPY_HELD: {
        "C190": {
            "with the copy: `held_match` null",
            "with the copy, as written and without the row: nothing recorded",
        },
        "C212": {
            "the copy back: `held_match` null",
            "the copy back, as written: nothing recorded",
        },
        "C213": {
            "T and its copy deleted, as written: accepted, the row as it was",
            "both edited alike, as written: accepted, the row as it was",
            "the `autobook-id` off both, as written: accepted, the row as it was",
        },
        "C214": {
            "the next review: `u` on the fee's line",
            "both deleted, the fee's `u` cleared: accepted, the row as it was",
        },
    },
    TRADE_COMMENT: {
        "C239": {"`(none)`: the comment does not say that `a` needs an account"},
    },
    TRADE_NONE: {
        "C239": {"`(none)`, `a` with an account typed over it: exit 5"},
    },
    STORED_GATE: {
        "C231": {
            "proposed to the own account: `?`, `full`, null, the gate's result",
            "proposed to the own account, `a`: exit 5",
            "a split proposed: `?`, `(split)`, `full`, null, the gate's result",
            "a split proposed, `a`: exit 5",
        },
    },
}

NONE_CONTRADICTED: Contradicted = {}

# How many parts no test covers though one could: `untested` or `defect`. #344 waits for
# them. A test that is written lowers the number; nothing raises it unseen.
OPEN_PARTS = 377

_ISSUE = re.compile(r"#[1-9][0-9]*")


def spec_cases(spec: str) -> set[str]:
    """The case IDs of the table in *Conformance*."""
    _, _, after = spec.partition("\n## Conformance\n")
    section, _, _ = after.partition("\n## ")
    return set(re.findall(r"(?m)^\| (C[0-9]+) \|", section))


def collected_names(directory: Path) -> set[str]:
    """``module.py::name`` of every test that pytest itself collects under ``directory``, as
    the gate selects them. Another process collects them: this one may run a part only."""
    done = subprocess.run(  # noqa: S603 - this interpreter and our own arguments
        [
            *(sys.executable, "-m", "pytest", "--collect-only", "-q", "-o", "addopts="),
            *("-m", "not live_paperless", "-p", "no:cacheprovider"),
            *("--rootdir", str(directory), str(directory)),
        ],
        cwd=directory,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    nodes = [line for line in done.stdout.splitlines() if "::" in line]
    return {node.partition("[")[0] for node in nodes}


def _wrong(cover: object, tests: Set[str]) -> str | None:
    """What is wrong with what a part says covers it, whatever is on record."""
    match cover:
        case Defect(sentence, _) if not sentence.strip():
            return "`defect` without its sentence"
        case Defect(_, issue) if not (_ISSUE.fullmatch(issue) or issue == TO_FILE):
            return "`defect` names no issue and is not to file"
        case Untested() | Unbuilt() | Defect():
            return None
        case (_, *_) if isinstance(cover, tuple) and all(isinstance(n, str) for n in cover):
            missing = [name for name in cover if name not in tests]
            return f"no test {', '.join(missing)}" if missing else None
        case _:
            return "neither a test nor a reason that is allowed"


def _recorded(
    waiting: Waiting, contradicted: Contradicted
) -> set[tuple[str, str, Unbuilt | Defect]]:
    """Each part on record as `unbuilt` or as a `defect`: its case, its label, the reason."""
    reasons: list[tuple[Unbuilt | Defect, Mapping[str, Set[str]]]] = [
        *((Unbuilt(issue), parts) for issue, parts in waiting.items()),
        *contradicted.items(),
    ]
    return {
        (case, label, reason)
        for reason, parts in reasons
        for case, labels in parts.items()
        for label in labels
    }


def failures(
    spec: str,
    listed: Mapping[str, Mapping[str, object]],
    tests: Set[str],
    waiting: Waiting = NONE_WAITS,
    contradicted: Contradicted = NONE_CONTRADICTED,
    open_parts: int = 0,
) -> list[str]:
    """Where the list and the specification's cases or the tests disagree. ``waiting`` is
    which parts are `unbuilt`, ``contradicted`` which are a `defect` and which one, and
    ``open_parts`` how many are `untested` or `defect`: no more and no fewer."""
    cases = spec_cases(spec)
    found = [f"{case}: not in the list" for case in sorted(cases - listed.keys())]
    found += [f"{case}: not a case of v1" for case in sorted(listed.keys() - cases)]
    found += [f"{case}: no part" for case, parts in listed.items() if not parts]
    covers = [
        (case, label, cover) for case, parts in listed.items() for label, cover in parts.items()
    ]
    for case, label, cover in covers:
        if not label.strip():
            found.append(f"{case}: a part without a label")
        wrong = _wrong(cover, tests)
        if wrong is not None:
            found.append(f"{case}, {label}: {wrong}")
    given = {
        (case, label, cover)
        for case, label, cover in covers
        if isinstance(cover, Unbuilt | Defect)
    }
    recorded = _recorded(waiting, contradicted)
    found += [
        f"{case}, {label}: {reason} is not on record for this part"
        for case, label, reason in sorted(given - recorded)
    ]
    found += [
        f"{case}, {label}: on record as {reason}, but not so in the list"
        for case, label, reason in sorted(recorded - given)
    ]
    left = sum(isinstance(cover, Untested | Defect) for _, _, cover in covers)
    if left != open_parts:
        found.append(f"{left} parts are `untested` or `defect`, not {open_parts}")
    return found


def test_every_case_of_the_specification_is_tested_or_on_record_why_not() -> None:
    spec = SPEC.read_text(encoding="utf-8")
    assert spec_cases(spec), "no case found in *Conformance*"

    names = collected_names(TESTS)
    assert failures(spec, CASES, names, WAITING, CONTRADICTED, OPEN_PARTS) == []


@pytest.mark.parametrize("issue", WAITING)
def test_no_part_that_is_covered_otherwise_can_be_called_unbuilt(issue: str) -> None:
    """Nor one beside a part that does wait, as C117's confirm beside its `apply --from`."""
    called = {case: dict.fromkeys(parts, Unbuilt(issue)) for case, parts in CASES.items()}
    otherwise = {
        f"{case}, {label}: {Unbuilt(issue)} is not on record for this part"
        for case, parts in CASES.items()
        for label, cover in parts.items()
        if cover != Unbuilt(issue)
    }
    assert otherwise

    found = failures(SPEC.read_text(encoding="utf-8"), called, frozenset(), WAITING)

    assert {each for each in found if "not on record" in each} == otherwise


def test_no_part_that_the_code_contradicts_can_be_called_untested() -> None:
    """The number of parts left without a test does not tell: it stays the same."""
    called = {
        case: {
            label: Untested() if isinstance(cover, Defect) else cover
            for label, cover in parts.items()
        }
        for case, parts in CASES.items()
    }
    hidden = {
        f"{case}, {label}: on record as {cover}, but not so in the list"
        for case, parts in CASES.items()
        for label, cover in parts.items()
        if isinstance(cover, Defect)
    }
    assert hidden

    found = failures(
        SPEC.read_text(encoding="utf-8"),
        called,
        frozenset(),
        WAITING,
        CONTRADICTED,
        OPEN_PARTS,
    )

    assert {each for each in found if "no test " not in each} == hidden


# --- each way the comparison fails, on invented input ----------------------------------------

SPECIMEN = """# A specification

## Conformance

| ID | Rule | Case | Outcome |
|---|---|---|---|
| C1 | R1 | a file | accepted |
| C2 | R1 | another | exit 5 |

## Open questions

| C9 | a row of another table |
"""
NAMES = frozenset({"test_a.py::test_one"})
COVERED = {"accepted": ("test_a.py::test_one",)}
APPLIED: Waiting = {"#38": {"C2": {"applied"}}}
TAKEN = Defect("The code takes it.")
REFUSED: Contradicted = {TAKEN: {"C2": {"refused"}}}
DROPPED = (
    "C2, refused: on record as Defect(sentence='The code takes it.', issue='to file'), but"
    " not so in the list"
)


def _compared(
    second: Mapping[str, object],
    waiting: Waiting = NONE_WAITS,
    contradicted: Contradicted = NONE_CONTRADICTED,
    open_parts: int = 0,
) -> list[str]:
    listed = {"C1": COVERED, "C2": second}
    return failures(SPECIMEN, listed, NAMES, waiting, contradicted, open_parts)


def test_a_list_that_agrees_with_the_cases_and_the_tests_passes() -> None:
    filed = Defect("The code takes it.", "#12")
    covers = {
        "tested": ("test_a.py::test_one",),
        "applied": Unbuilt("#38"),
        "refused": TAKEN,
        "refused at its line": filed,
        "untested": Untested(),
    }
    contradicted = {**REFUSED, filed: {"C2": {"refused at its line"}}}

    assert _compared(covers, APPLIED, contradicted, open_parts=3) == []


def test_a_case_that_is_not_in_the_list_fails() -> None:
    assert failures(SPECIMEN, {"C1": COVERED}, NAMES) == ["C2: not in the list"]


def test_a_listed_case_that_the_specification_does_not_have_fails() -> None:
    listed = {"C1": COVERED, "C2": COVERED, "C9": COVERED}

    assert failures(SPECIMEN, listed, NAMES) == ["C9: not a case of v1"]


def test_a_case_without_a_part_fails() -> None:
    assert _compared({}) == ["C2: no part"]


def test_a_named_test_that_does_not_exist_fails() -> None:
    cover = ("test_a.py::test_one", "test_a.py::test_two")

    assert _compared({"refused": cover}) == ["C2, refused: no test test_a.py::test_two"]


@pytest.mark.parametrize(
    "cover",
    [
        "approved",
        (),
        None,
        Unbuilt(""),
        Unbuilt("later"),
        Unbuilt("#1"),
        Defect("", "#12"),
        Defect("The code takes it.", ""),
    ],
    ids=[
        "another word",
        "no test",
        "nothing",
        "unbuilt without an issue",
        "unbuilt with no number",
        "unbuilt with an issue that builds none of it",
        "defect without a sentence",
        "defect without an issue",
    ],
)
def test_a_reason_that_is_not_allowed_or_lacks_what_it_needs_fails(cover: object) -> None:
    defects: Contradicted = {}
    if isinstance(cover, Defect):  # on record too, so that only what it lacks is wrong
        defects = {cover: {"C2": {"refused"}}}

    (found,) = _compared({"refused": cover}, contradicted=defects, open_parts=len(defects))

    assert found.startswith("C2, refused: ")


def test_a_part_without_a_label_fails() -> None:
    assert _compared({" ": COVERED["accepted"]}) == ["C2: a part without a label"]


def test_a_part_is_unbuilt_only_where_it_is_the_part_that_waits() -> None:
    applied = {"applied": Unbuilt("#38")}
    assert _compared({**COVERED, **applied}, APPLIED) == []

    beside = _compared({"accepted": Unbuilt("#38"), **applied}, APPLIED)
    by_another = _compared({"applied": Unbuilt("#127")}, {**APPLIED, "#127": {}})

    assert beside == ["C2, accepted: Unbuilt(issue='#38') is not on record for this part"]
    assert by_another == [
        "C2, applied: Unbuilt(issue='#127') is not on record for this part",
        "C2, applied: on record as Unbuilt(issue='#38'), but not so in the list",
    ]


@pytest.mark.parametrize("parts", [{"applied": COVERED["accepted"]}, COVERED])
def test_a_part_that_no_longer_waits_leaves_the_record(parts: Mapping[str, object]) -> None:
    """A test covers it by now, or the list has another label for it."""
    assert _compared(parts, APPLIED) == [
        "C2, applied: on record as Unbuilt(issue='#38'), but not so in the list"
    ]


def test_a_defect_that_becomes_untested_fails() -> None:
    """Though as many parts as before are left without a test."""
    assert _compared({"refused": TAKEN}, contradicted=REFUSED, open_parts=1) == []

    found = _compared({"refused": Untested()}, contradicted=REFUSED, open_parts=1)

    assert found == [DROPPED]


def test_a_defect_that_changes_places_with_an_untested_part_fails() -> None:
    """Though the numbers of either stay the same."""
    swapped = {"refused": Untested(), "nothing recorded": TAKEN}

    assert _compared(swapped, contradicted=REFUSED, open_parts=2) == [
        f"C2, nothing recorded: {TAKEN} is not on record for this part",
        DROPPED,
    ]


@pytest.mark.parametrize(
    "cover",
    [Defect("The code refuses it."), Defect("The code takes it.", "#12")],
    ids=["another sentence", "another issue"],
)
def test_a_defect_keeps_the_sentence_and_the_issue_on_record(cover: Defect) -> None:
    assert _compared({"refused": cover}, contradicted=REFUSED, open_parts=1) == [
        f"C2, refused: {cover} is not on record for this part",
        DROPPED,
    ]


@pytest.mark.parametrize("parts", [{"refused": COVERED["accepted"]}, COVERED])
def test_a_part_whose_defect_is_gone_leaves_the_record(parts: Mapping[str, object]) -> None:
    """A test covers it by now, or the list has another label for it."""
    assert _compared(parts, contradicted=REFUSED) == [DROPPED]


@pytest.mark.parametrize("cover", [Untested(), TAKEN])
def test_a_part_left_without_a_test_fails_unless_it_was_counted(cover: object) -> None:
    """So a list that marks every part `untested` does not pass."""
    contradicted = REFUSED if cover == TAKEN else NONE_CONTRADICTED
    assert _compared({"refused": cover}, contradicted=contradicted, open_parts=1) == []

    for counted in (0, 2):
        found = _compared({"refused": cover}, contradicted=contradicted, open_parts=counted)
        assert found == [f"1 parts are `untested` or `defect`, not {counted}"]


def test_only_what_pytest_collects_is_a_test(tmp_path: Path) -> None:
    (tmp_path / "test_sample.py").write_text(
        """import pytest

@pytest.fixture
def test_fixture():
    return 1

@pytest.mark.parametrize("n", [1, 2])
def test_one(n):
    def test_nested():
        pass

def test_helper():
    pass

test_helper.__test__ = False

def helper():
    pass
""",
        encoding="utf-8",
    )

    names = collected_names(tmp_path)

    assert names == {"test_sample.py::test_one"}
    listed = {"C1": COVERED, "C2": {"refused": ("test_sample.py::test_helper",)}}
    assert "C2, refused: no test test_sample.py::test_helper" in failures(
        SPECIMEN, listed, names
    )
