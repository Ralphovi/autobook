"""The rule-pattern language (proposal 0005 section 6.1, Ralphovi/autobook#186).

Every token, pattern and flag here is invented.

`autobook.pipeline.rule_pattern` is new with this change, so it is loaded inside each test
body, never at module scope or in a fixture: with the change reverted each test runs and
fails instead of the file failing to import, as `tests/test_mining.py` reaches the mining
library. The miner's own switch to it is checked on `mining.py`'s source, which exists
either way.
"""

from __future__ import annotations

import ast
import datetime
import functools
import importlib
import importlib.util
import re
import sys
import timeit
import traceback
from pathlib import Path
from typing import Any

import pytest

from autobook import contracts

RULE = "rule-7"
# Distinctive, so their absence from a message or a traceback means something.
PRIVATE_NAME = "XQ SYNTHETIC PRIVATE NAME QX"
CALLER_ERROR = "XQ THE CALLER'S OWN ERROR QX"


def rule_pattern() -> Any:
    """The module under test, loaded in the test body (see the module docstring)."""
    return importlib.import_module("autobook.pipeline.rule_pattern")


def mining() -> Any:
    return importlib.import_module("autobook.pipeline.mining")


def coa() -> contracts.CoaContract:
    """A synthetic chart of accounts, built the way `tests/test_mining.py`'s `coa()` is."""
    roots: dict[tuple[str, ...], contracts.Root] = {
        ("Aktiva", "Girokonto"): "assets",
        ("Ausgaben", "Lebensmittel"): "expenses",
    }
    return contracts.CoaContract(
        accounts=tuple(
            contracts.CoaAccount(path, root, datetime.date(2020, 1, 1), None, ("EUR",))
            for path, root in roots.items()
        )
    )


def chars(count: int) -> str:
    """`C(k)`: `count` synthetic non-BMP characters, two code points apart, so `re` cannot
    fold a class of them into a bitmap and checks it one member at a time."""
    return "".join(chr(0x10000 + 2 * i) for i in range(count))


def refused(module: Any, rule_id: str, pattern: object) -> Any:
    """The error ``compile_pattern`` refuses ``pattern`` with."""
    with pytest.raises(module.RulePatternError) as caught:
        module.compile_pattern(rule_id, pattern)
    return caught.value


def assert_private_refusal(error: BaseException, where: str, *private: str) -> None:
    """The refusal names ``where`` and a reason, shows none of ``private`` and nothing of
    the caller's error, and chains nothing."""
    message = str(error)
    reason = message.removeprefix(f"{where}: ")
    assert reason != message, message  # it starts with the rule
    assert reason.strip(), message  # and gives a reason
    shown = "".join(traceback.format_exception(error))
    for text in (*private, CALLER_ERROR):
        if text:
            assert text not in message
            assert text not in shown
    assert error.__cause__ is None
    assert error.__context__ is None


# --- (1) a token that ends in punctuation ---------------------------------------------


@pytest.mark.parametrize(
    ("token", "probes"),
    [
        ("MUSTER GMBH.", ["MUSTER GMBH.", "MUSTER GMBH. FILIALE 3"]),
        ("SHOP*", ["SHOP*", "SHOP* 123"]),
    ],
)
def test_the_literal_form_matches_a_token_that_ends_in_punctuation(
    token: str, probes: list[str]
) -> None:
    module = rule_pattern()
    pattern = module.compile_pattern(RULE, module.literal_pattern(token))

    for probe in probes:
        assert pattern.matches(probe), probe


# --- (2) the token boundary -------------------------------------------------------------


def test_the_literal_form_stops_at_the_end_of_a_word() -> None:
    module = rule_pattern()
    literal = module.compile_pattern(RULE, module.literal_pattern("ZETA"))
    written = module.compile_pattern(RULE, r"^ZETA(?!\w)")

    for pattern in (literal, written):
        assert pattern.matches("ZETA")
        assert pattern.matches("ZETA MARKT")
        assert not pattern.matches("ZETAX")


# Mined tokens, and probes around them: the token itself, longer tokens, a word character
# or a punctuation mark right after it, shorter ones and other tokens.
MINED_TOKENS = ("MUSTER GMBH.", "SHOP*", "ZETA", "ZETA MARKT", "A.B", "Q-1", "ΑΛΦΑ", "X")
PROBES = (
    *MINED_TOKENS,
    "",
    " ",
    "ZETAX",
    "ZETA.",
    "ZETA-",
    "ZETA_",
    "ZETA1",
    "XZETA",
    "ZETA MARKTS",
    "MUSTER GMBH",
    "MUSTER GMBH.X",
    "MUSTER GMBH. FILIALE 3",
    "SHOP",
    "SHOP**",
    "SHOP*X",
    "AXB",
    "A.BC",
    "A.B C",
    "Q-12",
    "Q-1 X",
    "ΑΛΦΑΣ",
    "ΑΛΦΑ 2",
    "X Y",
    "XY",
)


def test_the_module_matches_a_mined_key_exactly_when_re_match_does() -> None:
    # What keeps `mining._matching`'s sorted-prefix shortcut sound.
    module = rule_pattern()
    outcomes: set[bool] = set()
    for token in MINED_TOKENS:
        key = module.literal_pattern(token)
        compiled = module.compile_pattern(RULE, key)
        plain = re.compile(key)
        for probe in PROBES:
            expected = plain.match(probe) is not None
            assert compiled.matches(probe) == expected, (token, probe)
            outcomes.add(expected)

    assert outcomes == {True, False}


def test_the_literal_form_is_the_miners_anchoring_byte_for_byte() -> None:
    module = rule_pattern()
    for token in (*MINED_TOKENS, "-" * 3000, "A\\B", "TAB\tEND"):
        key = module.literal_pattern(token)
        assert key == "^" + re.escape(token) + r"(?!\w)"
        assert isinstance(key, str)


# --- (3) ambiguity flags ----------------------------------------------------------------


def test_a_flag_carries_where_the_literal_form_of_its_word_matches() -> None:
    module = rule_pattern()
    flags = module.compile_flags(["PAYPAL"])
    literal = module.compile_pattern(RULE, module.literal_pattern("PAYPAL"))

    assert flags.matches("PAYPAL .VENDORX")
    assert flags.matches("PAYPAL")
    assert not flags.matches("PAYPALX")
    for token in ("PAYPAL .VENDORX", "PAYPAL", "PAYPALX", "PAYPAL1", "X PAYPAL", "PAYPAL."):
        assert flags.matches(token) == literal.matches(token), token


def test_flags_that_share_a_prefix_each_carry() -> None:
    module = rule_pattern()
    flags = module.compile_flags(["PAYPAL", "PAY", "PAYPAL"])

    assert flags.matches("PAY")
    assert flags.matches("PAY X")
    assert flags.matches("PAYPAL X")
    assert not flags.matches("PAYP")
    assert not flags.matches("PAYPALS")


def test_the_empty_flag_set_matches_nothing_in_constant_time() -> None:
    module = rule_pattern()
    nothing = module.compile_flags([])
    for token in ("", " ", "A", "PAYPAL", "PAYPAL .VENDORX"):
        assert not nothing.matches(token), token

    token = "A" * 10_000_000
    # Each run times 100 matches; the best of five, so a loaded host does not fail it.
    runs = timeit.repeat(functools.partial(nothing.matches, token), number=100, repeat=5)
    assert min(runs) / 100 < 0.001


# --- (4) a refusal names the rule, never the pattern -------------------------------------

# One pattern for every reason a pattern is refused, each holding PRIVATE_NAME.
REFUSED_WITH_A_NAME = [
    pytest.param("^" + PRIVATE_NAME + "(", id="unclosed-group"),
    pytest.param("^" + PRIVATE_NAME + ")", id="unopened-group"),
    pytest.param("^[" + PRIVATE_NAME, id="unclosed-class"),
    pytest.param("^" + PRIVATE_NAME + "\\", id="lone-backslash"),
    pytest.param("^" + PRIVATE_NAME + "[Z-A]", id="re-refuses-the-range"),
    pytest.param("^" + PRIVATE_NAME + "A{0,99999999999}", id="re-refuses-the-count"),
    pytest.param("^(*" + PRIVATE_NAME + ")", id="nothing-to-repeat"),
    pytest.param("^" + PRIVATE_NAME + "A**", id="multiple-repeat"),
    pytest.param("^" + PRIVATE_NAME + "A{3,2}", id="reversed-counts"),
    pytest.param("^" + "(?:" * 101 + PRIVATE_NAME + ")" * 101, id="nested-too-deep"),
    pytest.param("^(" + PRIVATE_NAME + r")\1", id="backreference"),
    pytest.param("^" + PRIVATE_NAME + r"\A", id="escape"),
    pytest.param("^[" + PRIVATE_NAME + r"\b]", id="escape-in-class"),
    pytest.param("^[" + PRIVATE_NAME + r"\w-Z]", id="range-from-a-class"),
    pytest.param("^(?<=" + PRIVATE_NAME + ")A", id="lookbehind"),
    pytest.param("^(?i)" + PRIVATE_NAME, id="inline-flag"),
    pytest.param("^(?i:" + PRIVATE_NAME + ")", id="scoped-flag"),
    pytest.param("^(?#" + PRIVATE_NAME + ")A", id="comment"),
    pytest.param("^(?P<name>" + PRIVATE_NAME + ")", id="named-group"),
    pytest.param("^(?>" + PRIVATE_NAME + ")", id="atomic-group"),
    pytest.param("^" + PRIVATE_NAME + "A*+", id="possessive"),
    pytest.param("^" + PRIVATE_NAME + "{X}", id="lone-brace"),
    pytest.param("^" + PRIVATE_NAME + "A{,2}", id="no-least-count"),
    pytest.param("^[" + PRIVATE_NAME + "[]", id="bracket-in-class"),
    pytest.param("^[]" + PRIVATE_NAME + "]", id="bracket-first-in-class"),
    pytest.param("^[" + PRIVATE_NAME + "--]", id="set-operator"),
    pytest.param(PRIVATE_NAME, id="no-leading-caret"),
    pytest.param("^" + PRIVATE_NAME + "|B", id="top-level-bar"),
    pytest.param("^" + PRIVATE_NAME + "^B", id="late-caret"),
    pytest.param("^" + PRIVATE_NAME + "$B", id="early-dollar"),
    pytest.param("^(" + PRIVATE_NAME + "$)", id="dollar-in-a-group"),
    pytest.param("^" + PRIVATE_NAME + r"\b*", id="quantified-boundary"),
    pytest.param("^(?=" + PRIVATE_NAME + ")*B", id="quantified-lookahead"),
    pytest.param("^(?=" + PRIVATE_NAME + "+)B", id="quantifier-in-lookahead"),
    pytest.param("^(" + PRIVATE_NAME + "+)+", id="quantified-group-with-a-quantifier"),
    pytest.param("^(" + PRIVATE_NAME + "|AA)+$", id="quantified-group-with-an-alternation"),
    pytest.param("^" + PRIVATE_NAME + r"\w*\w*Z", id="second-variable-quantifier"),
    pytest.param("^" + PRIVATE_NAME + ".*.*X", id="second-variable-dot"),
    pytest.param("^" + PRIVATE_NAME + ".*A{1022}Z", id="over-the-step-bound"),
    pytest.param("^" + PRIVATE_NAME + "A" * 4096, id="too-long"),
    pytest.param("^(?:" + PRIVATE_NAME + ")*", id="matches-the-empty-string"),
    pytest.param("^(?!" + PRIVATE_NAME + ")", id="matches-the-empty-string-lookahead"),
]


@pytest.mark.parametrize("pattern", REFUSED_WITH_A_NAME)
def test_a_refusal_names_the_rule_and_never_the_pattern(pattern: str) -> None:
    module = rule_pattern()
    alone = refused(module, RULE, pattern)
    try:
        raise ValueError(CALLER_ERROR)
    except ValueError:
        handling = refused(module, RULE, pattern)

    for error in (alone, handling):
        assert_private_refusal(error, RULE, pattern, PRIVATE_NAME)


# The shapes the design names, as written there.
@pytest.mark.parametrize(
    "pattern",
    [
        "^(A",
        r"^(A)\1",
        "^(?<=A)B",
        "^(?i)A",
        "(?i)^A",
        "^(?P<name>A)",
        "^(?>A)",
        "^A*+",
        "A",
        "^A|B",
        "^A^B",
        "^A$B",
        r"^A\b*",
        "^(?=A)*B",
        "^(?=A+)B",
        "^(A+)+",
        "^(A|AA)+$",
        r"^\w*\w*Z",
        "^.*.*X",
        "^.*",
        "^",
        r"^(?!\w)",
    ],
)
def test_a_pattern_outside_the_language_is_refused(pattern: str) -> None:
    module = rule_pattern()
    error = refused(module, RULE, pattern)

    assert str(error).startswith(f"{RULE}: ")


def test_the_literal_form_of_the_empty_token_is_refused() -> None:
    module = rule_pattern()
    error = refused(module, RULE, module.literal_pattern(""))

    assert "empty string" in str(error)


def test_a_pattern_that_is_not_a_string_is_refused_at_its_rule() -> None:
    module = rule_pattern()
    error = refused(module, RULE, 12)

    assert str(error).startswith(f"{RULE}: ")


def test_nesting_is_refused_deterministically_before_re_runs_out_of_stack() -> None:
    module = rule_pattern()
    assert module.compile_pattern(RULE, "^" + "(?:" * 100 + "A" + ")" * 100).matches("A")
    # Deep enough that `re.compile` itself would raise RecursionError.
    for depth in (101, 600):
        error = refused(module, RULE, "^" + "(?:" * depth + "A" + ")" * depth)
        assert "nested" in str(error)


# --- the quantifiers: `{n}`, `{m,n}` and `{m,}`, counts read as `re` reads them ---------


@pytest.mark.parametrize("pattern", [r"^A{,2}Z", r"^A{,}Z", r"^A{,2}?Z"])
def test_a_count_range_with_no_least_count_is_refused(pattern: str) -> None:
    module = rule_pattern()
    assert re.compile(pattern).match("AZ")  # a quantifier to `re`, not a literal `{`

    assert "no least count" in str(refused(module, RULE, pattern))


@pytest.mark.parametrize(
    ("written", "plain"),
    [
        (r"^A{0000000002}Z", r"^A{2}Z"),
        (r"^.*A{2,0000000002}Z", r"^.*A{2}Z"),  # fixed, so no second variable quantifier
        (r"^.*A{02,2}Z", r"^.*A{2}Z"),
        (r"^A{0001,0003}Z", r"^A{1,3}Z"),
        (r"^A{000,}Z", r"^A*Z"),
    ],
)
def test_a_count_with_leading_zeros_is_the_same_count(written: str, plain: str) -> None:
    module = rule_pattern()
    compiled = module.compile_pattern(RULE, written)
    probes = ("Z", "AZ", "AAZ", "AAAZ", "AAAAZ", "AAZX", "XAAZ")

    found = [probe for probe in probes if compiled.matches(probe)]
    assert found == [probe for probe in probes if re.match(plain, probe)]
    assert found


def test_a_count_with_leading_zeros_costs_what_the_count_costs() -> None:
    module = rule_pattern()
    assert module.compile_pattern(RULE, "^.*A{0000001021}Z").matches("A" * 1021 + "Z")

    assert "step bound" in str(refused(module, RULE, "^.*A{0000001022}Z"))


@pytest.mark.parametrize("pattern", [r"^.*A{2,3}Z", r"^.*A{2,0000000003}Z"])
def test_a_count_range_is_variable_when_its_counts_differ(pattern: str) -> None:
    error = refused(rule_pattern(), RULE, pattern)

    assert "more than one variable quantifier" in str(error)


def test_a_count_too_long_for_int_is_refused_as_re_refuses_it() -> None:
    module = rule_pattern()
    pattern = "^A{" + "0" * 700 + "2}Z"
    limit = sys.get_int_max_str_digits()
    sys.set_int_max_str_digits(640)
    try:
        with pytest.raises(ValueError, match="digits"):
            re.compile(pattern)
        error = refused(module, RULE, pattern)
    finally:
        sys.set_int_max_str_digits(limit)

    assert str(error) == f"{RULE}: does not compile"
    assert error.__context__ is None


# --- (5) no super-linear backtracking survives load ---------------------------------------

REFUSED_SHAPES = [
    pytest.param(r"^(A|AA)+$", id="alternation-repeated"),
    pytest.param(r"^(A*)*B", id="star-of-star"),
    pytest.param(r"^(A+)+B", id="plus-of-plus"),
    pytest.param(r"^\w*\w*\w*\w*Z", id="four-word-stars"),
    pytest.param(r"^.*.*.*X", id="three-dot-stars"),
    pytest.param(r"^A?A?A?A?A?AAAAA", id="five-optionals"),
    pytest.param(r"^\w{0,999}\w{0,999}Z", id="two-ranges"),
    pytest.param(r"\w*Z", id="unanchored"),
]
# The step bound refuses these: the slow class, and each shape one step over the bound.
OVER_THE_BOUND = [
    pytest.param("^.*[^" + chars(2000) + "]{2000}!", id="slow-class"),
    pytest.param("^.*(){1022}!", id="empty-group-1022"),
    pytest.param("^.*(A){511}Z", id="group-511"),
    pytest.param("^.*A{1022}Z", id="count-1022"),
    pytest.param("^.*A{1021}Z$", id="count-1021-and-dollar"),
    pytest.param("^.*[^" + chars(1022) + "]!", id="class-of-1022"),
]
LONG_TOKEN = "Z" * 1000  # its literal form is accepted, written out below
ACCEPTED_SHAPES = [
    pytest.param(r"^.*Z", id="dot-star"),
    pytest.param(r"^\w*Z", id="word-star"),
    pytest.param(r"^(?:A|B|AB)\w{0,200}Z", id="alternation-then-range"),
    pytest.param(r"^[A-Z ]+Z(?!\w)", id="class-plus"),
    pytest.param(None, id="literal-form-of-1000"),
    pytest.param("^.*(){1021}!", id="empty-group-1021"),
    pytest.param("^.*(A){510}Z", id="group-510"),
    pytest.param("^.*A{1021}Z", id="count-1021"),
    pytest.param("^.*A{1020}Z$", id="count-1020-and-dollar"),
    pytest.param("^.*[^" + chars(1021) + "]!", id="class-of-1021"),
]


def test_the_limits_are_pinned() -> None:
    module = rule_pattern()

    assert module.MAX_STEPS == 65536
    assert module.MAX_STEPS_PER_CHARACTER == 1024
    assert module.MAX_PATTERN_LENGTH == 4096


@pytest.mark.parametrize("pattern", REFUSED_SHAPES)
def test_a_backtracking_shape_is_refused_at_compile(pattern: str) -> None:
    module = rule_pattern()
    refused(module, RULE, pattern)


@pytest.mark.parametrize("pattern", OVER_THE_BOUND)
def test_a_shape_over_the_step_bound_is_refused_for_it(pattern: str) -> None:
    module = rule_pattern()
    error = refused(module, RULE, pattern)

    assert "step bound" in str(error)


def test_the_fixed_step_limit_refuses_on_its_own() -> None:
    # No variable quantifier, so no steps per character: only MAX_STEPS can refuse these.
    # The leading `^` costs 1 step and `A{k}` costs 1 + k, so `^A{65534}` is 65,536 steps.
    module = rule_pattern()
    at_the_limit = module.compile_pattern(RULE, "^A{65534}")
    assert at_the_limit.matches("A" * 65534)
    assert not at_the_limit.matches("A" * 65533)

    one_over = "^A{65535}"  # 65,537 steps
    assert re.compile(one_over).match("A" * 65535)  # `re` itself takes it
    assert "step bound" in str(refused(module, RULE, one_over))


@pytest.mark.parametrize("pattern", ACCEPTED_SHAPES)
def test_the_worst_accepted_shapes_stay_fast(pattern: str | None) -> None:
    module = rule_pattern()
    compiled = module.compile_pattern(
        RULE, module.literal_pattern(LONG_TOKEN) if pattern is None else pattern
    )

    for length in (4_000, 16_000):
        probe = "A" * (length - 1) + "#"  # no pattern holds a `#`
        assert not compiled.matches(probe)
        # The best of three, so a loaded host does not fail it.
        runs = timeit.repeat(functools.partial(compiled.matches, probe), number=1, repeat=3)
        assert min(runs) < length / 4_000  # one second per 4,000 characters


# --- (6) exact literal forms always load; nothing compiles unchecked ---------------------


def test_an_exact_literal_form_loads_whatever_its_length() -> None:
    module = rule_pattern()
    token = "-" * 3000
    key = module.literal_pattern(token)
    assert len(key) > 6000  # `re.escape` doubles each `-`

    assert module.compile_pattern(RULE, key).matches(token)


def test_a_long_literal_form_loads_as_the_plain_string_a_rules_file_holds() -> None:
    # A rules file hands a mined key back as a plain `str`, not as the LiteralPattern
    # `literal_pattern` returns: the exemption is read from the text, not from the type.
    module = rule_pattern()
    token = "-" * 3000
    key = str(module.literal_pattern(token))
    assert type(key) is str
    assert key == "^" + re.escape(token) + r"(?!\w)"
    assert len(key) > module.MAX_PATTERN_LENGTH

    assert module.compile_pattern(RULE, key).matches(token)


@pytest.mark.parametrize("long_one", ["plain", "altered literal form"])
def test_a_long_pattern_that_is_not_a_literal_form_is_refused(long_one: str) -> None:
    module = rule_pattern()
    if long_one == "plain":
        pattern = "^" + "A" * 4096
    else:
        pattern = module.literal_pattern("-" * 3000).replace(r"\-", r"\d", 1)
    assert len(pattern) > module.MAX_PATTERN_LENGTH

    assert "longer than 4,096" in str(refused(module, RULE, pattern))
    # At the limit, the same kind of pattern loads.
    assert module.compile_pattern(RULE, "^" + "A" * 4095).matches("A" * 4095)


def test_nothing_compiles_a_pattern_unchecked() -> None:
    module = rule_pattern()

    assert not hasattr(module, "compile_mined")
    with pytest.raises(TypeError):
        module.RulePattern(object(), re.compile(".*"))


def test_nothing_returned_shows_a_pattern_or_a_token_in_its_repr() -> None:
    module = rule_pattern()
    returned = [
        module.literal_pattern(PRIVATE_NAME),
        module.compile_pattern(RULE, module.literal_pattern(PRIVATE_NAME)),
        module.compile_pattern(RULE, "^" + PRIVATE_NAME + ".*"),
        module.compile_flags(["XQSYNTHETICFLAGQX"]),
    ]

    for value in returned:
        assert PRIVATE_NAME not in repr(value)
        assert "XQSYNTHETICFLAGQX" not in repr(value)


HAND_WRITTEN_PROBES = (
    "ALPHA X",
    "BRAVO",
    "ABC MARKT",
    "2024 X",
    "ALPHA.*",
    "ABCX",
    "ABX",
    "ALPHA !!!",
    "SHOP GMBH.",
    "-]A",
    "QXY",
    "ΑΛΦΑά",
)


# A hand-written pattern may use every construct of the whitelist.
@pytest.mark.parametrize(
    "pattern",
    [
        r"^(?:ALPHA|BRAVO)\b",
        r"^[A-Z]+ MARKT(?!\w)",
        r"^\d{4} ",
        r"^(?=ALPHA)ALPHA\.\*",
        r"^.{3}X$",
        r"^.*?X",
        r"^[^\W\d]+ GMBH\.$",
        r"^(ALPHA)\s\S\D\W",
        r"^[\-\]A-C-]{2,}",
        r"^Q.{2,}",
        "^ΑΛΦΑ\\ά",
    ],
)
def test_a_pattern_inside_the_language_matches_as_re_does(pattern: str) -> None:
    module = rule_pattern()
    compiled = module.compile_pattern(RULE, pattern)
    plain = re.compile(pattern)

    found = [probe for probe in HAND_WRITTEN_PROBES if compiled.matches(probe)]
    assert found == [probe for probe in HAND_WRITTEN_PROBES if plain.match(probe) is not None]
    assert found


# --- (9) a long flag list loads; a non-word is refused ------------------------------------


def test_a_long_flag_list_loads() -> None:
    module = rule_pattern()
    words = [f"FLAG{number:08d}" for number in range(1000)]
    assert {len(word) for word in words} == {12}
    assert len("^(?:" + "|".join(words) + r")(?!\w)") > 13000

    flags = module.compile_flags(words)

    for word in (words[0], words[499], words[999]):
        assert flags.matches(word + " X")
    assert not flags.matches(words[499] + "X")
    # The miner takes the same list, as it does without the module.
    exclusions = mining().Exclusions(coa(), (), words)
    assert exclusions.carries_flag(words[499] + " X")
    assert not exclusions.carries_flag(words[499] + "X")


@pytest.mark.parametrize("word", ["A.B", "(?I)X", "lower", ""])
def test_a_flag_that_is_not_a_word_is_refused_by_position(word: str) -> None:
    module = rule_pattern()
    flags = ["PAYPAL", word]
    with pytest.raises(module.RulePatternError) as alone:
        module.compile_flags(flags)
    try:
        raise ValueError(CALLER_ERROR)
    except ValueError:
        with pytest.raises(module.RulePatternError) as handling:
            module.compile_flags(flags)

    for error in (alone.value, handling.value):
        assert_private_refusal(error, "ambiguity_flags[1]", word)
    # The miner validates first, and still names the position in its own error.
    with pytest.raises(mining().MiningError, match=re.escape("ambiguity_flags[1]:")):
        mining().Exclusions(coa(), (), flags)


def test_one_string_is_not_a_flag_list() -> None:
    module = rule_pattern()
    with pytest.raises(module.RulePatternError, match=r"^ambiguity_flags: "):
        module.compile_flags("PAYPAL")


# --- (10) the miner compiles every key through the module ---------------------------------


def miner_source() -> ast.Module:
    """`mining.py`'s syntax tree, from the file the import system would load."""
    spec = importlib.util.find_spec("autobook.pipeline.mining")
    assert spec is not None
    assert spec.origin is not None
    return ast.parse(Path(spec.origin).read_text(encoding="utf-8"))


def compile_sites(tree: ast.Module) -> list[str | None]:
    """The innermost function around each `re.compile(…)` call; `None` at module level."""
    modules = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
        if alias.name == "re"
    }
    functions = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "re"
        for alias in node.names
        if alias.name == "compile"
    }
    sites: list[str | None] = []

    def visit(node: ast.AST, function: str | None) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            function = node.name
        if isinstance(node, ast.Call):
            called = node.func
            if (
                isinstance(called, ast.Attribute)
                and called.attr == "compile"
                and isinstance(called.value, ast.Name)
                and called.value.id in modules
            ) or (isinstance(called, ast.Name) and called.id in functions):
                sites.append(function)
        for child in ast.iter_child_nodes(node):
            visit(child, function)

    visit(tree, None)
    return sites


def test_the_miner_compiles_with_re_only_at_module_level_and_in_tags() -> None:
    sites = compile_sites(miner_source())

    assert sites  # the module-level patterns are still found
    assert [site for site in sites if site not in (None, "_tags")] == []


def test_the_miner_no_longer_has_its_own_anchoring() -> None:
    defined = {
        node.name
        for node in ast.walk(miner_source())
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    }

    assert "_anchored" not in defined


def test_the_miner_imports_the_rule_pattern_module() -> None:
    module = "autobook.pipeline.rule_pattern"
    imports = [
        node
        for node in ast.walk(miner_source())
        if (isinstance(node, ast.Import) and any(alias.name == module for alias in node.names))
        or (isinstance(node, ast.ImportFrom) and node.module == module)
        or (
            isinstance(node, ast.ImportFrom)
            and node.module == "autobook.pipeline"
            and any(alias.name == "rule_pattern" for alias in node.names)
        )
    ]

    assert imports
