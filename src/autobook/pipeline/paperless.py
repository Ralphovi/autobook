"""paperless-ngx client: the read side of the bill matcher block of ch.5 section 5.2.

Design: `docs/design/architecture/05-building-block-view.md` (*Bill matcher*) and
proposal 0002 sections 1, 2, 4.1 and 5.2.

:class:`PaperlessReader` is what the rest of the pipeline depends on: bills, a
document's history, and a count of the visible documents outside a set of document
types. :class:`PaperlessClient` reads them from paperless-ngx's REST API (v10), and
:func:`lookup_token` reads its token from the Secret Service. This is the only module
that opens a network connection. What it holds to:

* every request is a ``GET``;
* a connection is only ever opened to the configured scheme, host and port. No
  redirect is followed, a ``next`` link to another origin is refused, and proxy
  environment variables are not read, so the token goes nowhere else. A list is asked
  for in paperless's largest page, so in practice it is one request. Of a ``next``
  link only the page number is used; every page is requested with the client's own
  query, bounded by the list's ``count``;
* nothing leaves it but the bill metadata of proposal 0002 section 4.1, original
  checksums, history actors and times, and counts. The document list is asked for
  those fields only, on every page, and a row with any other field is an error.
  paperless sends more with ``/metadata/`` (file names) and ``/history/`` (each
  entry's changed values, which can hold a title or content: 3.3.0 offers no way to
  leave them out); that is dropped unread;
* it logs nothing, and no error message quotes the token, a configured name or
  anything paperless sent: an error says what failed and where. Its errors are
  raised outside the handler that caught the cause, so none of them chains to an
  exception that holds such a value (``__cause__`` and ``__context__`` are None).

Pipeline module: must never import `beancount`.
"""

from __future__ import annotations

import contextlib
import datetime
import http.client
import json
import re
import subprocess
import urllib.parse
from collections import Counter
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from http import HTTPStatus
from typing import Any, Final, NoReturn, ParamSpec, Protocol, TypeVar

__all__ = [
    "AuditLogDisabledError",
    "Bill",
    "BillQueryResult",
    "HistoryEntry",
    "PaperlessClient",
    "PaperlessConfigurationError",
    "PaperlessError",
    "PaperlessReader",
    "PaperlessRefusedError",
    "PaperlessSecretError",
    "PaperlessUnreachableError",
    "SkipReason",
    "check_base_url",
    "lookup_token",
    "parse_total",
]

_ACCEPT: Final = "application/json; version=10"
# Only what a `Bill` needs, so `content` and `title` are never transferred.
_BILL_FIELDS: Final = "id,created,correspondent,document_type,custom_fields,tags"
_BILL_FIELD_NAMES: Final = frozenset(_BILL_FIELDS.split(","))
# paperless's largest page (`max_page_size` of `StandardPagination`, 3.3.0): a list
# shorter than this is one request, so it cannot change between two of its pages.
_PAGE_SIZE: Final = 100_000
_PAGE_NUMBER: Final = re.compile(r"[1-9][0-9]{0,8}")
_TIMEOUT_SECONDS: Final = 30.0
# Long enough for the user to answer a keyring unlock prompt.
_SECRET_TIMEOUT_SECONDS: Final = 60.0
_AUDIT_LOG_DISABLED: Final = b"Audit log is disabled"
_DEFAULT_PORTS: Final = {"http": 80, "https": 443}
_CENT_PLACES: Final = 2
# Printable ASCII without spaces: what http.client sends as it is. It refuses anything
# else in a URL or a header, and quotes a header value it refuses in its error, so a
# URL or a token with anything else is turned away before it gets there.
_PRINTABLE: Final = re.compile(r"[\x21-\x7e]+")
# What a surprise in paperless's JSON raises while it is read. A body nested deeper than
# the decoder can follow raises `RecursionError`.
_SHAPE_ERRORS: Final = (AttributeError, KeyError, RecursionError, TypeError, ValueError)
# A plain decimal number: no exponent, no `NaN`, no spaces, no digit separators.
_NUMBER: Final = re.compile(r"-?[0-9]{1,15}(?:\.(?P<fraction>[0-9]+))?")
# paperless's monetary form: an ISO 4217 code, then the number (`EUR42.90`).
_PREFIXED: Final = re.compile(r"(?P<currency>[A-Z]{3})(?P<number>.+)")

_Origin = tuple[str, str, int]
_P = ParamSpec("_P")
_T = TypeVar("_T")


# --- errors -----------------------------------------------------------------------


class PaperlessError(Exception):
    """Base of the client's errors; raised itself when an answer cannot be understood.

    That includes metadata that does not parse as JSON. Metadata that parses but has no
    usable checksum is no error: that document is skipped and counted (:class:`SkipReason`).
    """


class PaperlessUnreachableError(PaperlessError):
    """No HTTP answer: connection refused, timeout, name or TLS failure."""


class PaperlessRefusedError(PaperlessError):
    """paperless answered with a status other than 200 (a redirect included)."""

    def __init__(self, status: int) -> None:
        super().__init__(f"paperless refused the request with HTTP status {status}")
        self.status = status


class AuditLogDisabledError(PaperlessError):
    """History is unavailable because ``PAPERLESS_AUDIT_LOG_ENABLED`` is off."""


class PaperlessConfigurationError(PaperlessError):
    """The URL, the token or a name the caller gave does not fit this paperless."""


class PaperlessSecretError(PaperlessError):
    """The token could not be read from the Secret Service."""


# --- records ----------------------------------------------------------------------


class SkipReason(StrEnum):
    """Why a document of a bill type produced no :class:`Bill`.

    Its total is not usable, or its metadata parses as JSON but has no usable checksum. The
    total is judged first, and metadata is only asked for when it is usable, so one query
    counts a document under one reason.
    """

    MISSING = "missing_total"
    NO_CURRENCY = "no_currency"
    UNPARSEABLE = "unparseable_total"
    TOO_MANY_DECIMALS = "too_many_decimals"
    NOT_POSITIVE = "not_positive"
    # `/metadata/` answered with JSON that has no non-empty string `original_checksum`.
    MALFORMED_METADATA = "malformed_metadata"


@dataclass(frozen=True)
class Bill:
    """One bill's metadata (proposal 0002 section 4.1) and its original's checksum."""

    document_id: int
    total_cents: int
    currency: str
    created: datetime.date
    correspondent_id: int | None
    document_type_id: int
    tag_ids: tuple[int, ...]
    original_checksum: str


@dataclass(frozen=True)
class BillQueryResult:
    """The bills found, and how many documents were skipped for each reason."""

    bills: tuple[Bill, ...]
    skipped: Mapping[SkipReason, int]


@dataclass(frozen=True)
class HistoryEntry:
    """One change to a document: when, and the user who made it, if paperless names one."""

    timestamp: datetime.datetime
    actor: str | None


class PaperlessReader(Protocol):
    """What the pipeline reads from paperless."""

    def bills(
        self,
        *,
        document_types: Collection[str],
        created_from: datetime.date,
        created_to: datetime.date,
        total_field: str,
    ) -> BillQueryResult:
        """The documents of the named types created in the range, both ends included.

        ``total_field`` names the monetary custom field that holds the total. A document
        whose total is not usable, or whose metadata parses as JSON but has no usable
        checksum, is left out of ``bills`` and counted in ``skipped`` under its
        :class:`SkipReason`. Metadata that does not parse raises :class:`PaperlessError`, as
        any other answer that cannot be understood does.
        """
        ...

    def history(self, document_id: int) -> tuple[HistoryEntry, ...]:
        """The document's history, in the order paperless gives it."""
        ...

    def count_outside_types(self, allowed_types: Collection[str]) -> int:
        """How many visible documents have no type or one not named in ``allowed_types``."""
        ...


# --- parsing ----------------------------------------------------------------------


def parse_total(value: object) -> tuple[int, str] | SkipReason:
    """A monetary field's value as ``(cents, currency)``, or why it is not a bill total.

    Nothing is rounded or defaulted: a value without a currency, with more than two
    decimals or not above zero is a reason, not an amount.
    """
    if value is None or value == "":
        return SkipReason.MISSING
    prefixed = _PREFIXED.fullmatch(value) if isinstance(value, str) else None
    number = None if prefixed is None else _NUMBER.fullmatch(prefixed["number"])
    if prefixed is None or number is None:
        bare = isinstance(value, str) and _NUMBER.fullmatch(value)
        return SkipReason.NO_CURRENCY if bare else SkipReason.UNPARSEABLE
    if len(number["fraction"] or "") > _CENT_PLACES:
        return SkipReason.TOO_MANY_DECIMALS
    amount = Decimal(prefixed["number"])
    if amount <= 0:
        return SkipReason.NOT_POSITIVE
    # Exact whatever the caller's decimal context says; `scaleb` would obey it.
    numerator, denominator = amount.as_integer_ratio()
    return numerator * 100 // denominator, prefixed["currency"]


def _shaped(what: str, read: Callable[_P, _T], *args: _P.args, **kwargs: _P.kwargs) -> _T:
    """``read(*args, **kwargs)``, with a surprise in paperless's JSON as a client error.

    The error quotes none of what paperless sent, and it does not chain to the
    surprise either (a JSON error holds the whole body, a date error the value): it is
    raised after the ``with``, once the surprise is no longer being handled. A context
    manager cannot do that, because what its ``__exit__`` raises chains to the
    exception it was handed, ``from None`` or not.
    """
    with contextlib.suppress(*_SHAPE_ERRORS):
        return read(*args, **kwargs)
    raise PaperlessError(f"paperless's {what} is not in the expected v10 shape")


def _not_json(constant: str) -> NoReturn:
    """For `json.loads`, which takes `NaN` and the infinities unless told otherwise."""
    raise ValueError("a constant that JSON does not have")


def _int(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError("not an integer")
    return value


def _str(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise TypeError("not a non-empty string")
    return value


def _list(value: object) -> list[Any]:
    if not isinstance(value, list):
        raise TypeError("not a list")
    return value


def _int_at(value: Any, key: str) -> int:
    return _int(value[key])


def _str_at(value: Any, key: str) -> str:
    return _str(value[key])


@dataclass(frozen=True)
class _Listed:
    """A row of the document list, before its total is parsed and its checksum read."""

    document_id: int
    created: datetime.date
    correspondent_id: int | None
    document_type_id: int
    tag_ids: tuple[int, ...]
    total: object


def _listed(row: object, field_id: int) -> _Listed:
    if not isinstance(row, dict) or not row.keys() <= _BILL_FIELD_NAMES:
        # paperless ignored `fields`: what came back may hold title and content.
        raise PaperlessError("paperless sent document fields that were not asked for")
    correspondent = row["correspondent"]
    values = [
        entry["value"] for entry in _list(row["custom_fields"]) if entry["field"] == field_id
    ]
    return _Listed(
        document_id=_int(row["id"]),
        created=datetime.date.fromisoformat(row["created"]),
        correspondent_id=None if correspondent is None else _int(correspondent),
        document_type_id=_int(row["document_type"]),
        tag_ids=tuple(_int(tag) for tag in _list(row["tags"])),
        total=values[0] if values else None,
    )


def _list_page(page: Any) -> tuple[int, list[Any], set[int], str | None]:
    """A list page's ``count``, its rows, their ids and its ``next`` link."""
    results = _list(page["results"])
    ids = {_int(row["id"]) for row in results}
    link = None if page["next"] is None else _str(page["next"])
    return _int(page["count"]), results, ids, link


def _named_rows(rows: list[Any], wanted: str) -> list[Any]:
    return [row for row in rows if row["name"].casefold() == wanted]


def _monetary_field(row: Any) -> int:
    if row["data_type"] != "monetary":
        raise PaperlessConfigurationError("total_field: not a monetary custom field")
    return _int(row["id"])


def _history_entries(entries: object) -> tuple[HistoryEntry, ...]:
    return tuple(
        HistoryEntry(
            timestamp=datetime.datetime.fromisoformat(entry["timestamp"]),
            actor=None if entry["actor"] is None else _str(entry["actor"]["username"]),
        )
        for entry in _list(entries)
    )


# --- the configured origin --------------------------------------------------------


def _origin(url: urllib.parse.SplitResult) -> _Origin | None:
    """``(scheme, host, port)``, or None for what is not an http or https URL."""
    try:
        port = url.port
    except ValueError:
        return None
    if url.scheme not in _DEFAULT_PORTS or not url.hostname:
        return None
    return url.scheme, url.hostname, _DEFAULT_PORTS[url.scheme] if port is None else port


def _base_url(base_url: str) -> tuple[urllib.parse.SplitResult, _Origin]:
    if base_url and not _PRINTABLE.fullmatch(base_url):
        # http.client would refuse it on the first request, which would read as an
        # unreachable paperless; `urlsplit` would silently drop a tab or a newline.
        raise PaperlessConfigurationError(
            "the paperless URL holds a space, a control or a non-ASCII character"
            " (percent-encode its path; give an international host name in its xn-- form)"
        )
    try:
        url = urllib.parse.urlsplit(base_url)
    except ValueError:
        url = urllib.parse.urlsplit("")
    origin = _origin(url)
    if origin is None:
        raise PaperlessConfigurationError("the paperless URL is not an http or https URL")
    if url.username is not None or url.password is not None:
        raise PaperlessConfigurationError(
            "the paperless URL carries credentials; the token comes from the Secret Service"
        )
    if url.query or url.fragment:
        raise PaperlessConfigurationError("the paperless URL carries a query or a fragment")
    return url, origin


def check_base_url(base_url: str) -> None:
    """Refuse ``base_url`` as :func:`lookup_token` and :class:`PaperlessClient` would.

    For a caller that checks its settings before it reads the token. Raises
    :class:`PaperlessConfigurationError`, whose message never quotes the URL.
    """
    _base_url(base_url)


# --- Secret Service ---------------------------------------------------------------


def lookup_token(base_url: str) -> str:
    """The paperless token for ``base_url``, from the Secret Service.

    The attributes are ``service=autobook`` and ``paperless=<base_url without a
    trailing />`` (ch.8 section 8.8). ``secret-tool lookup`` is the one program
    Autobook starts (AGENTS.md); it never stores or clears a secret.
    """
    _base_url(base_url)
    # Each failure below is only noted in its handler and raised after it, so that the
    # error does not chain to the exception it replaces (`from None` would only hide
    # that one): a timeout holds what stdout already had, a decode error the secret.
    done: subprocess.CompletedProcess[bytes] | None = None
    failure = ""
    try:
        done = subprocess.run(  # noqa: S603 - AGENTS.md exception: argv list, no shell
            [  # noqa: S607 - AGENTS.md exception: `secret-tool`, resolved from PATH
                "secret-tool",
                "lookup",
                "service",
                "autobook",
                "paperless",
                base_url.rstrip("/"),
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=_SECRET_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        failure = type(error).__name__
    if done is None:
        raise PaperlessSecretError(f"secret-tool (libsecret) could not be run ({failure})")
    # stderr is never passed on, and stdout is the secret itself.
    if done.returncode != 0 or not done.stdout.strip():
        raise PaperlessSecretError(
            "no paperless token in the Secret Service for the attributes service=autobook,"
            f" paperless=<URL> (secret-tool exit {done.returncode})"
        )
    with contextlib.suppress(UnicodeDecodeError):
        return done.stdout.decode("utf-8").removesuffix("\n")
    raise PaperlessSecretError("the stored paperless token is not text")


# --- the live client --------------------------------------------------------------


class PaperlessClient:
    """A :class:`PaperlessReader` over paperless-ngx's REST API.

    ``base_url`` is the instance's ``http`` or ``https`` URL, with its path prefix if
    it is served under one. Names are resolved to ids on every call.
    """

    def __init__(self, base_url: str, token: str, *, timeout: float = _TIMEOUT_SECONDS) -> None:
        url, origin = _base_url(base_url)
        if not _PRINTABLE.fullmatch(token):
            raise PaperlessConfigurationError(
                "the paperless token is empty or holds a character no token has"
            )
        self._origin = origin
        self._root = f"{url.scheme}://{url.netloc}"
        self._prefix = url.path.rstrip("/")
        self._token = token
        self._timeout = timeout

    # -- PaperlessReader -----------------------------------------------------------

    def bills(
        self,
        *,
        document_types: Collection[str],
        created_from: datetime.date,
        created_to: datetime.date,
        total_field: str,
    ) -> BillQueryResult:
        if not document_types:
            # paperless ignores an empty filter, which would return every document.
            raise PaperlessConfigurationError("no bill document type was named")
        type_ids = self._type_ids(document_types, "document_types")
        field_id = self._monetary_field_id(total_field)
        query = {
            "fields": _BILL_FIELDS,
            "document_type__id__in": ",".join(map(str, sorted(type_ids))),
            "created__gte": created_from.isoformat(),
            "created__lte": created_to.isoformat(),
            "ordering": "id",
            "page_size": str(_PAGE_SIZE),
        }
        bills: list[Bill] = []
        skipped: Counter[SkipReason] = Counter()
        for row in self._rows("/api/documents/", query):
            listed = _shaped("document list", _listed, row, field_id)
            # paperless ignores a filter it does not know, so check what came back.
            if (
                listed.document_type_id not in type_ids
                or not created_from <= listed.created <= created_to
            ):
                raise PaperlessError("paperless returned a document outside the query")
            total = parse_total(listed.total)
            if isinstance(total, SkipReason):
                skipped[total] += 1
                continue
            checksum = self._original_checksum(listed.document_id)
            if checksum is None:
                skipped[SkipReason.MALFORMED_METADATA] += 1
                continue
            bills.append(
                Bill(
                    document_id=listed.document_id,
                    total_cents=total[0],
                    currency=total[1],
                    created=listed.created,
                    correspondent_id=listed.correspondent_id,
                    document_type_id=listed.document_type_id,
                    tag_ids=listed.tag_ids,
                    original_checksum=checksum,
                )
            )
        return BillQueryResult(bills=tuple(bills), skipped=dict(skipped))

    def history(self, document_id: int) -> tuple[HistoryEntry, ...]:
        status, body = self._get(f"{self._prefix}/api/documents/{document_id:d}/history/")
        if status == HTTPStatus.BAD_REQUEST and body.strip() == _AUDIT_LOG_DISABLED:
            raise AuditLogDisabledError(
                "paperless keeps no history: PAPERLESS_AUDIT_LOG_ENABLED is off"
            )
        return _shaped("document history", _history_entries, self._decode(status, body))

    def count_outside_types(self, allowed_types: Collection[str]) -> int:
        query = {"fields": "id", "page_size": "1"}
        if allowed_types:
            # Excluding the allowed types keeps the documents that have no type.
            type_ids = self._type_ids(allowed_types, "allowed_types")
            query["document_type__id__none"] = ",".join(map(str, sorted(type_ids)))
        page = self._json(self._target("/api/documents/", query))
        return _shaped("document count", _int_at, page, "count")

    # -- names ---------------------------------------------------------------------

    def _named(self, endpoint: str, name: str, where: str) -> dict[str, Any]:
        """The one object of ``endpoint`` called ``name``, ignoring case."""
        query = {"name__iexact": name, "page_size": str(_PAGE_SIZE)}
        rows = list(self._rows(f"/api/{endpoint}/", query))
        found = _shaped("name lookup", _named_rows, rows, name.casefold())
        if len(found) != 1:
            raise PaperlessConfigurationError(
                f"{where}: {len(found)} paperless {endpoint} of that name are visible to the"
                " token, not exactly one"
            )
        row: dict[str, Any] = found[0]
        return row

    def _type_ids(self, names: Collection[str], argument: str) -> set[int]:
        ids = set()
        for position, name in enumerate(names):
            row = self._named("document_types", name, f"{argument}[{position}]")
            ids.add(_shaped("document type", _int_at, row, "id"))
        return ids

    def _monetary_field_id(self, name: str) -> int:
        row = self._named("custom_fields", name, "total_field")
        return _shaped("custom field", _monetary_field, row)

    def _original_checksum(self, document_id: int) -> str | None:
        """The checksum in the document's metadata, or None if that JSON has no usable one.

        Only then is the document skipped. No answer, another status and a body that does
        not parse as JSON raise: a proxy's page with status 200 would come for every
        document, and a read that skipped them all would look like a success.
        """
        # No `?version=`: the current version's original, one checksum per stored file.
        status, body = self._get(f"{self._prefix}/api/documents/{document_id:d}/metadata/")
        if status != HTTPStatus.OK:
            raise PaperlessRefusedError(status)
        # Strict, as `_decode` is not: in a list, a `NaN` total costs its own document only.
        metadata = _shaped("answer", json.loads, body, parse_constant=_not_json)
        with contextlib.suppress(*_SHAPE_ERRORS):
            return _str_at(metadata, "original_checksum")
        return None

    # -- HTTP ----------------------------------------------------------------------

    def _target(self, path: str, query: Mapping[str, str]) -> str:
        return f"{self._prefix}{path}?{urllib.parse.urlencode(query)}"

    def _rows(self, path: str, query: Mapping[str, str]) -> Iterator[Any]:
        """The results of every page of a list, in paperless's order.

        Every page is requested with ``query`` itself, so no page loses the field
        selection or a filter: of a ``next`` link only the page number is used, once its
        origin and path are checked. The first page's ``count`` bounds the walk. Every
        page but the last must hold a row, the rows may not outnumber ``count`` or fall
        short of it, and an ``id`` that comes back twice is an error, not a second row.

        That bounds the walk and keeps each row once; it does not make a list that
        changes between two of its pages complete. A document deleted from an earlier
        page while another is added moves a row from the next page onto the one already
        read, and the count does not change. The callers ask for paperless's largest
        page, so a list that fits in it is read in one request and cannot change.
        """
        target = self._target(path, query)
        number = 1
        count: int | None = None
        seen: set[int] = set()
        while True:
            page = self._json(target)
            page_count, results, ids, link = _shaped("list page", _list_page, page)
            count = page_count if count is None else count
            if len(ids) != len(results) or ids & seen:
                raise PaperlessError("paperless's list holds the same id twice")
            seen |= ids
            if len(seen) > count:
                raise PaperlessError("paperless's list holds more entries than its count")
            if link is not None and not results:
                raise PaperlessError("paperless's list has an empty page that is not the last")
            yield from results
            if link is None:
                break
            number += 1
            if self._next_page(target, path, link) != number:
                raise PaperlessError("paperless's `next` link does not name the following page")
            target = self._target(path, {**query, "page": str(number)})
        if len(seen) != count:
            raise PaperlessError("paperless's list holds fewer entries than its count")

    def _next_page(self, current: str, path: str, link: str) -> int:
        """The page number a ``next`` link names, if it is the same list on this origin."""
        try:
            url = urllib.parse.urlsplit(urllib.parse.urljoin(self._root + current, link))
        except ValueError:
            url = urllib.parse.urlsplit("")
        if _origin(url) != self._origin:
            raise PaperlessConfigurationError(
                "paperless's `next` link points at another origin than the configured URL and"
                " was not followed (check PAPERLESS_URL and the reverse proxy's headers)"
            )
        pages = urllib.parse.parse_qs(url.query).get("page", [])
        if url.path != self._prefix + path or len(pages) != 1:
            raise PaperlessError("paperless's `next` link is not a page of the same list")
        if not _PAGE_NUMBER.fullmatch(pages[0]):
            raise PaperlessError("paperless's `next` link does not name the following page")
        return int(pages[0])

    def _get(self, target: str) -> tuple[int, bytes]:
        """One ``GET`` on the configured origin: the status and the body.

        ``http.client`` connects to the host it is given and nowhere else: it follows no
        redirect and reads no proxy variable.
        """
        scheme, host, port = self._origin
        connect = (
            http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
        )
        connection = connect(host, port, timeout=self._timeout)
        status: int | None = None
        failure = ""
        try:
            connection.request(
                "GET",
                target,
                headers={"Accept": _ACCEPT, "Authorization": f"Token {self._token}"},
            )
            response = connection.getresponse()
            status = response.status
            return status, response.read()
        except (OSError, ValueError, http.client.HTTPException) as error:
            # Only the type: http.client's messages, and the part of a body that broke
            # off, hold what the server sent. The error is raised below, after this
            # handler, so that it does not chain to the one caught here.
            failure = type(error).__name__
        finally:
            connection.close()
        if status is not None and status != HTTPStatus.OK:
            # The body broke off, but paperless had answered: still a refusal.
            raise PaperlessRefusedError(status)
        raise PaperlessUnreachableError(f"paperless could not be reached ({failure})")

    def _decode(self, status: int, body: bytes) -> Any:
        if status != HTTPStatus.OK:
            raise PaperlessRefusedError(status)
        return _shaped("answer", json.loads, body)

    def _json(self, target: str) -> Any:
        return self._decode(*self._get(target))
