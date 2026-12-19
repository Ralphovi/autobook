"""The rule-pattern language — proposal 0005 section 6.1, *Rule-pattern language*.

One definition of what a rule's memo pattern is and how it matches a normalised token, for
every rule that has one: a mined pattern, a hand-written one, an LLM-drafted one, and the
ambiguity flags (tier 3).

* :func:`literal_pattern` builds the **literal form** of a token,
  ``"^" + re.escape(token) + "(?!\\w)"``: the pattern the miner proposes.
* :func:`compile_pattern` is the one way to compile a pattern, and checks every pattern. A
  pattern outside the language is refused with :class:`RulePatternError`, whose message
  names the rule and gives a reason, never the pattern or a memo. An exact literal form
  is always accepted, whatever its length, except the empty token's.
* :func:`compile_flags` builds the matcher for a list of ambiguity-flag words. It takes
  words, never pattern text.
* :meth:`RulePattern.matches` says whether a compiled pattern matches a token.

A pattern is Python ``re`` syntax with no flags, restricted to a whitelist that the small
scanner here reads (``re``'s own parser is private, and is never imported). Every accepted
pattern starts with ``^``, holds at most one variable quantifier, and has a step bound
``a + b·n`` (the backtracking steps of one match on a token of ``n`` characters) within
:data:`MAX_STEPS` and :data:`MAX_STEPS_PER_CHARACTER`. The check is made when a pattern is
compiled, never by a timeout, so a rule's result never depends on the machine's load.

A pattern may hold a private name and a token is a memo with its noise removed (ch.8
section 8.5), so neither is in an error message or in the ``repr`` of anything returned
here.

Pipeline module: must never import `beancount`.
"""

from __future__ import annotations

import re
import string
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final, Literal, NoReturn, final

__all__ = [
    "MAX_PATTERN_LENGTH",
    "MAX_STEPS",
    "MAX_STEPS_PER_CHARACTER",
    "LiteralPattern",
    "RulePattern",
    "RulePatternError",
    "compile_flags",
    "compile_pattern",
    "is_flag_word",
    "literal_pattern",
]

# A pattern longer than this is refused, unless it is an exact literal form.
MAX_PATTERN_LENGTH: Final = 4096
# The step bound `a + b·n` of an accepted pattern: `a` at most MAX_STEPS, and `b` at most
# MAX_STEPS_PER_CHARACTER. At 1,024 the slowest accepted shape costs about 4 µs per token
# character on CPython 3.14. Raising a limit is additive: no accepted pattern is refused.
MAX_STEPS: Final = 65536
MAX_STEPS_PER_CHARACTER: Final = 1024

# CPython's `re` compiler recurses for every nested group and runs out of stack about 490
# deep (3.14, called from a shallow stack). A fixed limit far below that keeps "does not
# compile" deterministic, whatever the caller's stack depth.
_MAX_DEPTH: Final = 100

_START: Final = "^"
_END: Final = r"(?!\w)"
_UNESCAPE: Final = re.compile(r"\\(.)", re.DOTALL)
# The ambiguity-flag words, as `mining.Exclusions` has always accepted them.
_FLAG_WORD: Final = re.compile(r"[A-Z0-9]+")
# The empty flag set: anchored at the token's start, so `match` gives up at once.
_NO_FLAG: Final = re.compile(r"^(?!)")
_FLAG_LIST: Final = "ambiguity_flags"

# Only this module holds it, so only `compile_pattern` and `compile_flags` build a
# RulePattern: there is no way to compile a pattern unchecked.
_BUILT_HERE: Final = object()

# `re` reads only ASCII letters and digits as escape letters and repetition counts.
_ASCII_ALNUM: Final = frozenset(string.ascii_letters + string.digits)
_DIGITS: Final = frozenset(string.digits)
_CLASS_ESCAPES: Final = frozenset("wWdDsS")
_SET_OPERATORS: Final = frozenset("-&~|")

# The reasons a pattern is refused. None of them holds any part of the pattern.
_NOT_A_STRING: Final = "the pattern is not a string"
_TOO_LONG: Final = (
    f"longer than {MAX_PATTERN_LENGTH:,} characters and not the literal form of a token"
)
_NO_START: Final = "does not start with `^`"
_LATE_START: Final = "a `^` after the start"
_EARLY_END: Final = "a `$` before the end of the pattern, or inside a group"
_TOP_ALTERNATION: Final = "a `|` outside every group: the branch after it is not anchored"
_UNCOMPILABLE: Final = "does not compile"
_UNCLOSED_GROUP: Final = "does not compile: a group is not closed"
_UNOPENED_GROUP: Final = "does not compile: a `)` closes no group"
_UNCLOSED_CLASS: Final = "does not compile: a class is not closed"
_LONE_BACKSLASH: Final = "does not compile: it ends in a lone backslash"
_NOTHING_TO_REPEAT: Final = "does not compile: a quantifier with nothing to repeat"
_MULTIPLE_REPEAT: Final = "does not compile: a quantifier on a quantifier"
_REVERSED_COUNTS: Final = "does not compile: a `{m,n}` with `m` over `n`"
_TOO_DEEP: Final = f"does not compile: groups nested more than {_MAX_DEPTH} deep"
_BAD_ESCAPE: Final = (
    r"an escape other than `\w \W \d \D \s \S \b` or a backslash before punctuation"
)
_BAD_CLASS_ESCAPE: Final = (
    r"an escape in a class other than `\w \W \d \D \s \S` or a backslash before punctuation"
)
_BACKREFERENCE: Final = "a backreference or an octal escape"
_LOOKBEHIND: Final = "a lookbehind"
_NAMED_GROUP: Final = "a named group or a named backreference"
_ATOMIC_GROUP: Final = "an atomic group"
_EXTENSION: Final = "an inline flag, a comment or a conditional group"
_POSSESSIVE: Final = "a possessive quantifier"
_LONE_BRACE: Final = r"a `{` that does not start a quantifier (write `\{`)"
_NO_LEAST_COUNT: Final = "a `{,n}` or `{,}` with no least count (write `{0,n}` or `*`)"
_CLASS_BRACKET: Final = r"a `[` inside a class (write `\[`)"
_CLASS_FIRST: Final = r"a `]` first in a class (write `\]`)"
_CLASS_OPERATOR: Final = "a set operator `--`, `&&`, `~~` or `||` in a class"
_CLASS_RANGE: Final = r"does not compile: a range in a class from or to a `\w`-style class"
_REPEATED_ASSERTION: Final = r"a quantifier on `^`, `$`, `\b` or a lookahead"
_IN_LOOKAHEAD: Final = "a quantifier inside a lookahead"
_NESTED_REPEAT: Final = "a quantified group that holds a quantifier or an alternation"
_SECOND_VARIABLE: Final = "more than one variable quantifier (`?`, `*`, `+`, `{m,n}`, `{m,}`)"
_OVER_BOUND: Final = (
    f"over the step bound: more than {MAX_STEPS:,} steps, or more than "
    f"{MAX_STEPS_PER_CHARACTER:,} steps per token character"
)
_MATCHES_EMPTY: Final = "matches the empty string, so it decides a row with no token text"
_NOT_A_FLAG_LIST: Final = "expected a list of words, not one string"
_NOT_A_FLAG_WORD: Final = "not an ambiguity flag: expected a word of `A-Z` and `0-9`"


class RulePatternError(ValueError):
    """A pattern outside the rule-pattern language, or a flag that is not a flag word.

    The message is ``<rule id>: <reason>``. It never holds the pattern, which may hold a
    private name, or a memo or token; the caller adds the file and line. The error is
    raised with ``__cause__`` and ``__context__`` both ``None``, even when the caller is
    handling another exception, so a traceback shows nothing of either.
    """


@final
class LiteralPattern(str):
    """The literal form of a token: a ``str`` whose ``repr`` does not show it."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "LiteralPattern(...)"


@final
class RulePattern:
    """A compiled rule pattern or flag set. Built only by :func:`compile_pattern` and
    :func:`compile_flags`.

    Neither the pattern nor any token is in the ``repr``.
    """

    __slots__ = ("_compiled",)

    def __init__(self, key: object, compiled: re.Pattern[str]) -> None:
        if key is not _BUILT_HERE:
            raise TypeError("a RulePattern is built only by compile_pattern or compile_flags")
        self._compiled = compiled

    def matches(self, token: str) -> bool:
        """Whether the pattern matches the normalised ``token``.

        ``Pattern.match``: every accepted pattern starts with ``^`` and no flag is allowed,
        so it gives what ``search`` would, and a miss of an anchored pattern does not
        depend on ``search`` giving up early.
        """
        return self._compiled.match(token) is not None

    def __eq__(self, other: object) -> bool:
        """The same pattern, so that two rules read from a file can be compared."""
        if not isinstance(other, RulePattern):
            return NotImplemented
        return self._compiled == other._compiled

    def __hash__(self) -> int:
        return hash(self._compiled)

    def __repr__(self) -> str:
        return "RulePattern(...)"


def literal_pattern(token: str) -> LiteralPattern:
    """The literal form of ``token``: ``"^" + re.escape(token) + "(?!\\w)"``.

    It matches a token that starts with ``token`` where no word character follows, so
    ``MUSTER GMBH.`` and ``SHOP*`` match themselves (``\\b`` after a non-word character
    would need a word character next) and ``ZETA`` does not match ``ZETAX``.
    """
    return LiteralPattern(_START + re.escape(token) + _END)


def is_flag_word(word: object) -> bool:
    """Whether ``word`` is an ambiguity-flag word: a non-empty ``str`` of ``A-Z``, ``0-9``."""
    return type(word) is str and _FLAG_WORD.fullmatch(word) is not None


def compile_pattern(rule_id: str, pattern: str) -> RulePattern:
    """Compile the ``pattern`` of the rule ``rule_id``, or refuse it.

    An exact literal form (``pattern == literal_pattern(t)`` for some ``t``) is accepted
    whatever its length, and no step bound applies to it: it has no quantifier and no
    alternation, so it cannot backtrack. Every other pattern is checked against the whole
    language (proposal 0005 section 6.1). Either way a pattern that matches the empty
    string is refused.

    Raises :class:`RulePatternError` with the message ``<rule_id>: <reason>``.
    """
    pattern = _string(rule_id, pattern)
    if not _is_literal_form(pattern):
        if len(pattern) > MAX_PATTERN_LENGTH:
            _refuse(rule_id, _TOO_LONG)
        constant, per_character = _Scanner(rule_id, pattern).step_bound()
        if constant > MAX_STEPS or per_character > MAX_STEPS_PER_CHARACTER:
            _refuse(rule_id, _OVER_BOUND)
    compiled = _compile(rule_id, pattern)
    if compiled.match("") is not None:
        _refuse(rule_id, _MATCHES_EMPTY)
    return RulePattern(_BUILT_HERE, compiled)


def compile_flags(flags: Iterable[str]) -> RulePattern:
    """The matcher for the ambiguity flags ``flags``: a token carries a flag ``W`` when the
    literal form of ``W`` matches it.

    Each flag must be a flag word (:func:`is_flag_word`); a flag that is not one is refused
    with :class:`RulePatternError`, located at ``ambiguity_flags[<i>]``. The words are
    combined as ``^(?:W1|…|Wn)(?!\\w)``: anchored, literals and one alternation only, so a
    match costs at most the words' total length, and neither the length limit nor the step
    bound applies. No flag at all matches no token, in constant time.
    """
    if isinstance(flags, str):
        _refuse(_FLAG_LIST, _NOT_A_FLAG_LIST)
    words = tuple(flags)
    for position, word in enumerate(words):
        if not is_flag_word(word):
            _refuse(f"{_FLAG_LIST}[{position}]", _NOT_A_FLAG_WORD)
    unique = sorted(set(words))
    if not unique:
        return RulePattern(_BUILT_HERE, _NO_FLAG)
    alternatives = "|".join(re.escape(word) for word in unique)
    return RulePattern(_BUILT_HERE, re.compile(_START + "(?:" + alternatives + ")" + _END))


def _refuse(rule_id: str, reason: str) -> NoReturn:
    """Raise the refusal with nothing chained: no cause, and no exception being handled."""
    try:
        raise RulePatternError(f"{rule_id}: {reason}") from None
    except RulePatternError as error:
        error.__context__ = None
        raise


def _string(rule_id: str, pattern: object) -> str:
    # Typed `object` so the runtime check is not dead code to the type checker: a rules
    # file can hold a number where a pattern belongs.
    if not isinstance(pattern, str):
        _refuse(rule_id, _NOT_A_STRING)
    return pattern


def _is_literal_form(pattern: str) -> bool:
    """Whether ``pattern`` is ``literal_pattern(t)`` for some ``t``.

    Exact: strip the anchors, undo the escaping, and check that escaping again gives back
    the same text. Should a later Python escape differently, an old literal form is only
    checked as any other pattern is.
    """
    if not (pattern.startswith(_START) and pattern.endswith(_END)):
        return False
    body = pattern[len(_START) : len(pattern) - len(_END)]
    return re.escape(_UNESCAPE.sub(r"\1", body)) == body


def _compile(rule_id: str, pattern: str) -> re.Pattern[str]:
    try:
        return re.compile(pattern)
    except (re.error, OverflowError):  # OverflowError: a count over `re`'s own maximum
        _refuse(rule_id, _UNCOMPILABLE)


# --- the scanner ----------------------------------------------------------------------

# A step count `a + b·n` on a token of `n` characters, as `(a, b)`.
_Steps = tuple[int, int]
_ZERO: Final[_Steps] = (0, 0)
_ONE: Final[_Steps] = (1, 0)


def _add(left: _Steps, right: _Steps) -> _Steps:
    return (left[0] + right[0], left[1] + right[1])


def _times(left: _Steps, right: _Steps) -> _Steps:
    # Two counts that both grow with `n` never meet: a pattern has one variable quantifier.
    assert left[1] * right[1] == 0  # noqa: S101 - the scanner refuses a second one first
    return (left[0] * right[0], left[0] * right[1] + left[1] * right[0])


_Kind = Literal["atom", "assertion", "group", "lookahead"]


@dataclass(frozen=True)
class _Item:
    """One item of a branch: its steps and its ways (how many ways it can match)."""

    steps: _Steps
    ways: _Steps = _ONE
    kind: _Kind = "atom"
    quantified: bool = False
    holds_quantifier: bool = False
    holds_alternation: bool = False


_ATOM: Final = _Item(_ONE)
_ASSERTION: Final = _Item(_ONE, kind="assertion")


class _Group:
    """An open group: its closed branches so far and the branch being read."""

    def __init__(self, kind: _Kind) -> None:
        self.kind = kind
        self.closed_steps = _ZERO  # the sum over closed branches of 1 + steps(branch)
        self.closed_ways = _ZERO  # the sum over closed branches of ways(branch)
        self.steps = _ZERO  # the branch being read, without `last`
        self.ways = _ONE
        self.last: _Item | None = None  # the item a quantifier would apply to
        self.holds_quantifier = False
        self.holds_alternation = False

    def append(self, item: _Item) -> None:
        self.settle()
        self.last = item

    def settle(self) -> None:
        """Fold ``last`` in: ``steps(x, rest) = steps(x) + ways(x)·steps(rest)``."""
        if self.last is not None:
            self.steps = _add(self.steps, _times(self.ways, self.last.steps))
            self.ways = _times(self.ways, self.last.ways)
            self.last = None

    def close_branch(self) -> None:
        self.settle()
        self.closed_steps = _add(self.closed_steps, _add(_ONE, self.steps))
        self.closed_ways = _add(self.closed_ways, self.ways)
        self.steps, self.ways = _ZERO, _ONE


class _Scanner:
    """Reads one pattern against the whitelist and computes its step bound.

    It accepts literal characters, escaped literals, ``\\w \\W \\d \\D \\s \\S``, bracket
    classes, ``.``, ``\\b``, the leading ``^`` and a trailing ``$``, plain and
    non-capturing groups, lookaheads, ``|`` inside a group and the quantifiers
    ``? * + {n} {m,n} {m,}``, greedy or lazy, with their counts read as ``re`` reads them.
    Everything else is refused, ``{,n}`` and ``{,}`` too. Where ``re`` reads a character
    two ways (a ``{`` that starts no quantifier, a ``]`` first in a class) the scanner
    refuses rather than guess.
    """

    def __init__(self, rule_id: str, pattern: str) -> None:
        self._rule_id = rule_id
        self._text = pattern
        self._at = 0
        self._groups = [_Group("group")]  # the whole pattern, as one branch
        self._variable = False  # a variable quantifier was read

    def step_bound(self) -> _Steps:
        """The pattern's step bound ``(a, b)``; refuses a pattern outside the whitelist."""
        if not self._text.startswith(_START):
            self._refuse(_NO_START)
        self._groups[0].append(_ASSERTION)  # the leading `^` adds one step
        self._at = len(_START)
        while self._at < len(self._text):
            self._read(self._text[self._at])
        if len(self._groups) > 1:
            self._refuse(_UNCLOSED_GROUP)
        whole = self._groups[0]
        whole.settle()
        return whole.steps

    def _refuse(self, reason: str) -> NoReturn:
        _refuse(self._rule_id, reason)

    def _read(self, char: str) -> None:
        if char == "\\":
            self._escape()
        elif char == "[":
            self._class()
        elif char == "(":
            self._open()
        elif char == ")":
            self._close()
        elif char == "|":
            self._alternation()
        elif char in "?*+{":
            self._quantifier()
        elif char == "^":
            self._refuse(_LATE_START)
        elif char == "$":
            self._end()
        else:  # a literal character, or `.`
            self._groups[-1].append(_ATOM)
            self._at += 1

    def _escape(self) -> None:
        char = self._escaped(self._at)
        self._at += 2
        if char == "b":
            self._groups[-1].append(_ASSERTION)
        elif char in _CLASS_ESCAPES or char not in _ASCII_ALNUM:
            self._groups[-1].append(_ATOM)
        elif char in _DIGITS:
            self._refuse(_BACKREFERENCE)
        else:
            self._refuse(_BAD_ESCAPE)

    def _escaped(self, at: int) -> str:
        """The character after the backslash at ``at``."""
        if at + 1 == len(self._text):
            self._refuse(_LONE_BACKSLASH)
        return self._text[at + 1]

    def _class(self) -> None:
        """A bracket class: ``1 +`` its members steps. A member is a character, an escape
        or a range; the negating ``^`` is not one."""
        text = self._text
        at = self._at + 1
        if text.startswith("^", at):
            at += 1
        if text.startswith("]", at):
            self._refuse(_CLASS_FIRST)
        members = 0
        while not text.startswith("]", at):
            first, at = self._member(at)
            if text.startswith("-", at) and not text.startswith(("-]", "--"), at):
                last, at = self._member(at + 1)
                if first or last:
                    self._refuse(_CLASS_RANGE)
            members += 1
        self._at = at + 1
        self._groups[-1].append(_Item((1 + members, 0)))

    def _member(self, at: int) -> tuple[bool, int]:
        """One character or escape of a class at ``at``: whether it is a ``\\w``-style
        class, and where it ends."""
        text = self._text
        if at == len(text):
            self._refuse(_UNCLOSED_CLASS)
        char = text[at]
        if char == "[":
            self._refuse(_CLASS_BRACKET)
        if char in _SET_OPERATORS and text.startswith(char, at + 1):
            self._refuse(_CLASS_OPERATOR)
        if char != "\\":
            return False, at + 1
        escaped = self._escaped(at)
        if escaped in _CLASS_ESCAPES:
            return True, at + 2
        if escaped in _ASCII_ALNUM:
            self._refuse(_BAD_CLASS_ESCAPE)
        return False, at + 2

    def _open(self) -> None:
        text, at = self._text, self._at
        if not text.startswith("(?", at):
            kind: _Kind = "group"
            width = 1
        elif text.startswith("(?:", at):
            kind, width = "group", 3
        elif text.startswith(("(?=", "(?!"), at):
            kind, width = "lookahead", 3
        else:
            self._refuse(_extension(text, at))
        if len(self._groups) > _MAX_DEPTH:
            self._refuse(_TOO_DEEP)
        self._groups.append(_Group(kind))
        self._at = at + width

    def _close(self) -> None:
        if len(self._groups) == 1:
            self._refuse(_UNOPENED_GROUP)
        group = self._groups.pop()
        group.close_branch()
        outer = self._groups[-1]
        outer.holds_quantifier |= group.holds_quantifier
        outer.holds_alternation |= group.holds_alternation
        # A lookahead does not backtrack into its branches once it has matched: one way.
        ways = group.closed_ways if group.kind == "group" else _ONE
        outer.append(
            _Item(
                group.closed_steps,
                ways,
                group.kind,
                holds_quantifier=group.holds_quantifier,
                holds_alternation=group.holds_alternation,
            )
        )
        self._at += 1

    def _alternation(self) -> None:
        if len(self._groups) == 1:
            self._refuse(_TOP_ALTERNATION)
        group = self._groups[-1]
        group.close_branch()
        group.holds_alternation = True
        self._at += 1

    def _end(self) -> None:
        if self._at != len(self._text) - 1 or len(self._groups) > 1:
            self._refuse(_EARLY_END)
        self._groups[0].append(_ASSERTION)  # the trailing `$` costs one step
        self._at += 1

    def _quantifier(self) -> None:
        least, most, at = self._counts()
        text = self._text
        if text.startswith("+", at):
            self._refuse(_POSSESSIVE)
        if text.startswith("?", at):  # lazy: the same bound as greedy
            at += 1
        group = self._groups[-1]
        item = self._repeatable(group.last)
        if most != least:
            if self._variable:
                self._refuse(_SECOND_VARIABLE)
            self._variable = True
            # `1 + (m+1)·s` steps plus `s` per character, in `1 + n` ways.
            steps = (1 + (least + 1) * item.steps[0], item.steps[0])
            group.last = _Item(steps, (1, 1), quantified=True)
        else:  # a fixed count: `1 + n·s` steps, one way
            group.last = _Item((1 + least * item.steps[0], 0), quantified=True)
        group.holds_quantifier = True
        self._at = at

    def _repeatable(self, item: _Item | None) -> _Item:
        """``item``, if a quantifier may apply to it. It then has one way and fixed steps."""
        if item is None:
            self._refuse(_NOTHING_TO_REPEAT)
        if item.quantified:
            self._refuse(_MULTIPLE_REPEAT)
        if item.kind in ("assertion", "lookahead"):
            self._refuse(_REPEATED_ASSERTION)
        if any(group.kind == "lookahead" for group in self._groups):
            self._refuse(_IN_LOOKAHEAD)
        if item.holds_quantifier or item.holds_alternation:
            self._refuse(_NESTED_REPEAT)
        return item

    def _counts(self) -> tuple[int, int | None, int]:
        """The quantifier at the current position: least and most count (``None``: no
        most), and where it ends.

        A ``{`` is read as ``re`` reads it: ``{n}``, ``{m,n}`` or ``{m,}``, each count a
        run of the digits ``0``-``9`` read as a decimal number, so ``{02}`` is ``{2}`` and
        ``{2,02}`` a fixed count. A ``{,n}`` or ``{,}`` is outside the whitelist, and a
        ``{`` that ``re`` would read as a literal must be escaped.
        """
        text, at = self._text, self._at
        char = text[at]
        if char != "{":
            return (0, 1, at + 1) if char == "?" else (int(char == "+"), None, at + 1)
        least, at = self._count(at + 1)
        most = least
        comma = text.startswith(",", at)
        if comma:
            most, at = self._count(at + 1)
        if not text.startswith("}", at) or (least is None and not comma):
            self._refuse(_LONE_BRACE)
        if least is None:
            self._refuse(_NO_LEAST_COUNT)
        if most is not None and most < least:
            self._refuse(_REVERSED_COUNTS)
        return least, most, at + 1

    def _count(self, at: int) -> tuple[int | None, int]:
        """The count written in the digits at ``at`` (``None`` when there are none), and
        where it ends: ``int`` of the digits, as ``re`` reads it, leading zeros and all."""
        text = self._text
        end = at
        while end < len(text) and text[end] in _DIGITS:
            end += 1
        if end == at:
            return None, end
        try:
            return int(text[at:end]), end
        except ValueError:  # more digits than `int` converts; `re`'s own `int` fails too
            self._refuse(_UNCOMPILABLE)


def _extension(text: str, at: int) -> str:
    """Why the ``(?`` group extension at ``at`` is refused."""
    if text.startswith(("(?<=", "(?<!"), at):
        return _LOOKBEHIND
    if text.startswith("(?P", at):
        return _NAMED_GROUP
    if text.startswith("(?>", at):
        return _ATOMIC_GROUP
    return _EXTENSION
