"""CryptET RSS discovery and resilient signal-page parsing using only stdlib."""

from __future__ import annotations

import html
import re
import socket
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from html.entities import html5
from html.parser import HTMLParser
from typing import Callable, Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse, urlunparse
from urllib.request import (
    HTTPRedirectHandler,
    OpenerDirector,
    Request,
    build_opener,
)

from .models import Side, Signal, TradingModelError


DEFAULT_BASE_URL = "https://cryptet.com"
DEFAULT_RSS_URL = "https://cryptet.com/ru/signals/rss"
DEFAULT_USER_AGENT = "CryptET-Terminal/0.1 (+local signal reader)"
_MAX_RESPONSE_BYTES = 2_000_000
CRYPTET_HOSTS = frozenset({"cryptet.com", "www.cryptet.com"})


class CryptETRedirectHandler(HTTPRedirectHandler):
    """Разрешать редиректы только внутри HTTPS-домена CryptET.

    Полностью запретить их нельзя: вход в Premium определяет успех по конечному
    URL после редиректа, а публичные ссылки на сигналы переезжают между
    локализованными и каноническими путями.  Но допускать переход на чужой хост
    тоже нельзя — иначе проверка домена в ``_validate_signal_url`` обходится
    одним ответом 302, и парсер сигналов получит стороннюю страницу.
    """

    def redirect_request(  # type: ignore[override]
        self,
        req: Request,
        fp: object,
        code: int,
        msg: str,
        headers: object,
        newurl: str,
    ) -> Request | None:
        parsed = urlparse(newurl)
        if parsed.scheme != "https" or (parsed.hostname or "").lower() not in (
            CRYPTET_HOSTS
        ):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def build_cryptet_opener() -> OpenerDirector:
    """Собрать opener, который не выходит за пределы домена CryptET."""

    return build_opener(CryptETRedirectHandler())


class CryptETError(RuntimeError):
    """Base error for the CryptET source adapter."""


class CryptETNetworkError(CryptETError):
    """Raised when the source cannot be reached safely."""


class CryptETParseError(CryptETError):
    """Raised when provider data is missing or internally inconsistent."""


@dataclass(frozen=True, slots=True)
class SignalReference:
    """One signal link discovered in RSS."""

    url: str
    source_id: str
    title: str | None = None
    published_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class SignalFailure:
    """Sanitized per-link failure that is safe to show in an audit log."""

    url: str
    error_type: str
    message: str


@dataclass(frozen=True, slots=True)
class DiscoveryResult:
    """Successfully parsed signals plus isolated per-link failures."""

    signals: tuple[Signal, ...]
    failures: tuple[SignalFailure, ...]


@dataclass(frozen=True, slots=True)
class SignalLifecycle:
    """Credential-free state observed on an existing CryptET signal page."""

    source_id: str
    source_url: str | None
    state: str
    pair: str | None = None
    entry_price: Decimal | None = None
    exit_price: Decimal | None = None
    result_points: Decimal | None = None

    def to_dict(self) -> dict[str, str | None]:
        return {
            "source_id": self.source_id,
            "source_url": self.source_url,
            "state": self.state,
            "pair": self.pair,
            "entry_price": (
                None if self.entry_price is None else str(self.entry_price)
            ),
            "exit_price": None if self.exit_price is None else str(self.exit_price),
            "result_points": (
                None if self.result_points is None else str(self.result_points)
            ),
        }


class CryptETClient:
    """Discover and download signals without coupling parsing to the network.

    A custom ``fetcher`` makes deterministic tests possible.  A configured
    ``OpenerDirector`` may carry a legitimate authenticated cookie session; this
    adapter does not attempt to bypass CryptET access controls.
    """

    def __init__(
        self,
        *,
        rss_url: str = DEFAULT_RSS_URL,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 15.0,
        user_agent: str = DEFAULT_USER_AGENT,
        opener: OpenerDirector | None = None,
        fetcher: Callable[[str], str | bytes] | None = None,
    ) -> None:
        if timeout <= 0 or timeout > 120:
            raise ValueError("timeout must be between 0 and 120 seconds")
        self.rss_url = str(rss_url)
        self.base_url = str(base_url).rstrip("/")
        self.timeout = float(timeout)
        self.user_agent = str(user_agent).strip() or DEFAULT_USER_AGENT
        self.opener = opener or build_cryptet_opener()
        self.fetcher = fetcher

    def discover_references(self, *, limit: int | None = None) -> list[SignalReference]:
        """Fetch RSS and return deduplicated newest-first references."""

        if limit is not None and limit < 0:
            raise ValueError("limit cannot be negative")
        source = self._fetch_text(self.rss_url, accept="application/rss+xml, text/xml")
        references = parse_rss(source, base_url=self.base_url)
        if limit is not None:
            references = references[:limit]
        return references

    def discover_signal_urls(self, *, limit: int | None = None) -> list[str]:
        """Return only signal URLs for callers that do not need RSS metadata."""

        return [item.url for item in self.discover_references(limit=limit)]

    def fetch_signal(self, url: str) -> Signal:
        """Download and parse one signal URL."""

        safe_url = self._validate_signal_url(url)
        source = self._fetch_text(safe_url, accept="text/html, application/xhtml+xml")
        return parse_signal_html(source, source_url=safe_url)

    def fetch_signal_lifecycle(self, url: str) -> SignalLifecycle:
        """Download an existing signal page and read its current provider state."""

        safe_url = self._validate_signal_url(url)
        source = self._fetch_text(safe_url, accept="text/html, application/xhtml+xml")
        return parse_signal_lifecycle_html(source, source_url=safe_url)

    def fetch_latest(self, *, limit: int = 10) -> DiscoveryResult:
        """Parse an RSS batch while isolating failures to their individual URLs."""

        if not 1 <= int(limit) <= 100:
            raise ValueError("limit must be between 1 and 100")
        signals: list[Signal] = []
        failures: list[SignalFailure] = []
        for reference in self.discover_references(limit=int(limit)):
            try:
                signals.append(self.fetch_signal(reference.url))
            except CryptETError as exc:
                failures.append(
                    SignalFailure(
                        url=reference.url,
                        error_type=type(exc).__name__,
                        message=str(exc),
                    )
                )
        return DiscoveryResult(tuple(signals), tuple(failures))

    poll = fetch_latest

    def _validate_signal_url(self, url: str) -> str:
        absolute = urljoin(f"{self.base_url}/", str(url).strip())
        parsed = urlparse(absolute)
        base_host = (urlparse(self.base_url).hostname or "").lower()
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or host not in {base_host, f"www.{base_host}"}:
            raise CryptETNetworkError("RSS returned a signal URL outside CryptET")
        if "/signals/" not in parsed.path:
            raise CryptETNetworkError("RSS returned an invalid signal URL")
        return urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", "", ""))

    def _fetch_text(self, url: str, *, accept: str) -> str:
        if self.fetcher is not None:
            try:
                result = self.fetcher(url)
            except Exception as exc:
                raise CryptETNetworkError("custom source fetch failed") from exc
            if isinstance(result, bytes):
                if len(result) > _MAX_RESPONSE_BYTES:
                    raise CryptETNetworkError("CryptET response is too large")
                try:
                    return result.decode("utf-8-sig")
                except UnicodeDecodeError as exc:
                    raise CryptETParseError("CryptET response is not UTF-8") from exc
            if isinstance(result, str):
                if len(result.encode("utf-8", errors="ignore")) > _MAX_RESPONSE_BYTES:
                    raise CryptETNetworkError("CryptET response is too large")
                return result
            raise CryptETNetworkError("custom source fetcher returned an invalid value")

        request = Request(
            url,
            headers={
                "User-Agent": self.user_agent,
                "Accept": accept,
                "Accept-Language": "ru,en;q=0.8",
            },
            method="GET",
        )
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                raw = response.read(_MAX_RESPONSE_BYTES + 1)
                if len(raw) > _MAX_RESPONSE_BYTES:
                    raise CryptETNetworkError("CryptET response is too large")
                charset = response.headers.get_content_charset() or "utf-8"
        except HTTPError as exc:
            if exc.code in {401, 403}:
                raise CryptETNetworkError(
                    "CryptET denied access; check the authorized session"
                ) from exc
            raise CryptETNetworkError(f"CryptET returned HTTP {exc.code}") from exc
        except (URLError, socket.timeout, TimeoutError) as exc:
            raise CryptETNetworkError("CryptET is temporarily unreachable") from exc
        except OSError as exc:
            raise CryptETNetworkError("CryptET connection failed") from exc
        try:
            return raw.decode(charset, errors="strict")
        except (LookupError, UnicodeDecodeError) as exc:
            raise CryptETParseError("CryptET returned undecodable text") from exc


def parse_rss(xml_source: str | bytes, *, base_url: str = DEFAULT_BASE_URL) -> list[SignalReference]:
    """Parse RSS/Atom signal entries and preserve feed order.

    CryptET currently uses an HTML named entity in an XML title, so named HTML
    entities are repaired without decoding the five XML-reserved entities.
    """

    if isinstance(xml_source, bytes):
        try:
            text = xml_source.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise CryptETParseError("RSS is not valid UTF-8") from exc
    elif isinstance(xml_source, str):
        text = xml_source.lstrip("\ufeff")
    else:
        raise CryptETParseError("RSS source must be text or bytes")
    text = _repair_xml_named_entities(text)
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise CryptETParseError("CryptET RSS is malformed") from exc

    references: list[SignalReference] = []
    seen: set[str] = set()
    entries = [node for node in root.iter() if _local_name(node.tag) in {"item", "entry"}]
    for entry in entries:
        title = _child_text(entry, {"title"})
        link = _entry_link(entry)
        guid = _child_text(entry, {"guid", "id"})
        candidate = link or guid
        if not candidate:
            continue
        url = urljoin(f"{base_url.rstrip('/')}/", candidate.strip())
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            continue
        url = urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", "", ""))
        source_id = source_id_from_url(url)
        if source_id in seen:
            continue
        seen.add(source_id)
        published_text = _child_text(entry, {"pubdate", "published", "updated"})
        references.append(
            SignalReference(
                url=url,
                source_id=source_id,
                title=title,
                published_at=_parse_feed_datetime(published_text),
            )
        )
    if not references:
        raise CryptETParseError("CryptET RSS contains no signal links")
    return references


def discover_signal_urls(
    xml_source: str | bytes, *, base_url: str = DEFAULT_BASE_URL
) -> list[str]:
    """Parse an already-downloaded feed and return only signal URLs."""

    return [item.url for item in parse_rss(xml_source, base_url=base_url)]


def parse_signal_references_html(
    source: str | bytes, *, base_url: str = DEFAULT_BASE_URL
) -> list[SignalReference]:
    """Extract stable ``/signals/one/...`` links from the authenticated home page."""

    if isinstance(source, bytes):
        try:
            markup = source.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise CryptETParseError("CryptET page is not valid UTF-8") from exc
    elif isinstance(source, str):
        markup = source
    else:
        raise CryptETParseError("CryptET page must be text or bytes")
    if len(markup) > _MAX_RESPONSE_BYTES:
        raise CryptETParseError("CryptET page is too large")
    parser = _SignalCardsHTMLParser()
    try:
        parser.feed(markup)
        parser.close()
    except Exception as exc:
        raise CryptETParseError("CryptET page HTML is malformed") from exc

    expected_host = (urlparse(base_url).hostname or "").lower()
    references: list[SignalReference] = []
    seen: set[str] = set()
    card_links: list[tuple[str, str, datetime | None]] = []
    card_hrefs: set[str] = set()
    for card in parser.cards:
        card_links.append((card.href, card.title, card.published_at))
        card_hrefs.add(card.href)
    card_links.extend(
        (url, title, None)
        for url, title in parser.links
        if url not in card_hrefs
    )
    for raw_url, title, card_time in card_links:
        absolute = urljoin(f"{base_url.rstrip('/')}/", raw_url)
        parsed = urlparse(absolute)
        if (
            parsed.scheme != "https"
            or (parsed.hostname or "").lower()
            not in {expected_host, f"www.{expected_host}"}
            or not re.search(
                r"/signals/(?:one|last)/[a-z0-9]+_[a-z0-9]+(?:/|$)",
                parsed.path,
                re.I,
            )
        ):
            continue
        published_at = card_time or _datetime_from_signal_path(parsed.path)
        path = parsed.path.rstrip("/")
        if "/signals/last/" in path and published_at is not None:
            pair_match = re.search(
                r"/signals/last/([a-z0-9]+_[a-z0-9]+)$",
                path,
                flags=re.IGNORECASE,
            )
            assert pair_match is not None
            # CryptET's og:url canonical deliberately omits the language
            # prefix even though localized home links include /ru/.
            path = f"/signals/one/{pair_match.group(1).lower()}"
            path = (
                f"{path}/{published_at.year:04d}/{published_at.month:02d}/"
                f"{published_at.day:02d}/{published_at.hour:02d}"
                f"{published_at.minute:02d}"
            )
        url = urlunparse((parsed.scheme, parsed.netloc, path, "", "", ""))
        source_id = source_id_from_url(url)
        if source_id in seen:
            continue
        seen.add(source_id)
        references.append(
            SignalReference(
                url=url,
                source_id=source_id,
                title=_clean_text(title) or None,
                published_at=published_at,
            )
        )
    if not references:
        raise CryptETParseError("CryptET page contains no signal links")
    return references


def parse_signal_html(source: str | bytes, *, source_url: str | None = None) -> Signal:
    """Extract pair, direction, prices, validity, and stable id from one page."""

    if isinstance(source, bytes):
        try:
            markup = source.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise CryptETParseError("signal page is not valid UTF-8") from exc
    elif isinstance(source, str):
        markup = source
    else:
        raise CryptETParseError("signal page must be text or bytes")
    if len(markup) > _MAX_RESPONSE_BYTES:
        raise CryptETParseError("signal page is too large")

    parser = _SignalHTMLParser()
    try:
        parser.feed(markup)
        parser.close()
    except Exception as exc:
        raise CryptETParseError("signal page HTML is malformed") from exc

    canonical = urljoin(source_url or DEFAULT_BASE_URL, parser.canonical_url or "")
    pair = _extract_pair(parser.visible_text, canonical or source_url)
    side = _extract_side(parser)
    valid_from, close_at = _extract_times(parser.rows)
    entry, tp, sl = _extract_prices(parser.rows)
    stable_url = _normalize_source_url(canonical or source_url)
    source_id = (
        source_id_from_url(stable_url)
        if stable_url
        else f"cryptet:{pair.lower()}:{int(valid_from.timestamp())}"
    )

    try:
        return Signal(
            pair=pair,
            side=side,
            entry=entry,
            tp=tp,
            sl=sl,
            valid_from=valid_from,
            close_at=close_at,
            source_id=source_id,
            source_url=stable_url,
        )
    except TradingModelError as exc:
        raise CryptETParseError(f"inconsistent signal values: {exc}") from exc


def parse_signal_lifecycle_html(
    source: str | bytes, *, source_url: str | None = None
) -> SignalLifecycle:
    """Read active/executed/cancelled state without requiring active-order fields.

    CryptET replaces the active card with a result card.  Consequently the
    regular signal parser cannot be used for follow-up monitoring once a deal
    becomes ``Исполнен`` or ``Отменен``.  Instruction text is excluded before
    matching statuses because it describes those same words on every page.
    """

    if isinstance(source, bytes):
        try:
            markup = source.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise CryptETParseError("signal page is not valid UTF-8") from exc
    elif isinstance(source, str):
        markup = source
    else:
        raise CryptETParseError("signal page must be text or bytes")
    if len(markup) > _MAX_RESPONSE_BYTES:
        raise CryptETParseError("signal page is too large")

    parser = _SignalHTMLParser()
    try:
        parser.feed(markup)
        parser.close()
    except Exception as exc:
        raise CryptETParseError("signal page HTML is malformed") from exc

    canonical = urljoin(source_url or DEFAULT_BASE_URL, parser.canonical_url or "")
    stable_url = _normalize_source_url(canonical or source_url)
    source_id = (
        source_id_from_url(stable_url)
        if stable_url
        else source_id_from_url(str(source_url or "cryptet:unknown"))
    )
    visible = _clean_text(parser.visible_text)
    main_text = re.split(
        r"\b(?:инструкции|instructions)\b", visible, maxsplit=1, flags=re.IGNORECASE
    )[0]
    folded = main_text.casefold()

    if parser.card_state == "executed" or re.search(
        r"\bисполнен\b|\bexecuted\b|\bfilled\b", folded
    ):
        state = "executed"
    elif parser.card_state == "cancelled" or re.search(
        r"\bотмен[её]н\b|\bcancelled\b|\bcanceled\b", folded
    ):
        state = "cancelled"
    elif re.search(
        r"\bподождите\b|\bдо открытия\b|\bwait\b.*\bopen", folded
    ):
        state = "delayed"
    elif parser.card_side is not None or re.search(
        r"\btake\s*profit\b|\bstop\s*loss\b|\bпокупайте\b|\bпродавайте\b",
        folded,
    ):
        state = "active"
    else:
        state = "unknown"

    try:
        pair = _extract_pair(main_text, stable_url or source_url)
    except CryptETParseError:
        pair = None

    row_entry, row_exit, row_points = _result_values_from_rows(parser.rows)
    entry_price = row_entry or _labelled_result_price(
        main_text,
        (
            r"куплено\s+за",
            r"продано\s+за",
            r"bought\s+(?:at|for)",
            r"sold\s+(?:at|for)",
        ),
        first=True,
    )
    exit_price = row_exit or _labelled_result_price(
        main_text,
        (
            r"продано\s+за",
            r"куплено\s+за",
            r"sold\s+(?:at|for)",
            r"bought\s+(?:at|for)",
        ),
        first=False,
    )
    points_match = re.search(
        r"(?:прибыль|убыток|profit|loss)[^+\-\d]{0,40}([+\-]?\d+(?:[.,]\d+)?)",
        main_text,
        flags=re.IGNORECASE,
    )
    result_points = (
        row_points
        if row_points is not None
        else (
            _signed_decimal(points_match.group(1))
            if points_match is not None
            else None
        )
    )
    return SignalLifecycle(
        source_id=source_id,
        source_url=stable_url,
        state=state,
        pair=pair,
        entry_price=entry_price,
        exit_price=exit_price,
        result_points=result_points,
    )


def _labelled_result_price(
    text: str, labels: tuple[str, ...], *, first: bool
) -> Decimal | None:
    matches: list[tuple[int, Decimal]] = []
    for label in labels:
        for match in re.finditer(
            rf"(?:{label})\s*[:—-]?\s*(\d+(?:[.,]\d+)?)",
            text,
            flags=re.IGNORECASE,
        ):
            try:
                matches.append((match.start(), _decimal_price(match.group(1))))
            except CryptETParseError:
                continue
    if not matches:
        return None
    matches.sort(key=lambda item: item[0])
    return matches[0 if first else -1][1]


def _result_values_from_rows(
    rows: Iterable[_ParsedRow],
) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
    trade_prices: list[Decimal] = []
    result_points: Decimal | None = None
    for row in rows:
        label = row.text.casefold()
        if re.search(
            r"куплено\s+за|продано\s+за|bought\s+(?:at|for)|sold\s+(?:at|for)",
            label,
        ):
            price = _row_price(row)
            if price is not None:
                trade_prices.append(price)
        if re.search(r"прибыль|убыток|profit|loss", label):
            encoded = re.search(
                r"\bf\s*\(\s*(['\"])(.*?)\1\s*\)",
                row.scripts,
                flags=re.DOTALL,
            )
            if encoded:
                result_points = _signed_decimal(
                    decode_cryptet_value(encoded.group(2))
                )
            if result_points is None:
                numeric = re.findall(r"[+\-]?\d+(?:[.,]\d+)?", row.text)
                if numeric:
                    result_points = _signed_decimal(numeric[-1])
    entry = trade_prices[0] if trade_prices else None
    exit_price = trade_prices[-1] if len(trade_prices) >= 2 else None
    return entry, exit_price, result_points


def _signed_decimal(value: str) -> Decimal | None:
    try:
        result = Decimal(str(value).strip().replace(",", "."))
    except (InvalidOperation, ValueError):
        return None
    return result if result.is_finite() else None


def decode_cryptet_value(encoded: str) -> str:
    """Decode the small character substitution used by current signal pages."""

    table = "09-+25.,487 631"
    decoded: list[str] = []
    for index, character in enumerate(encoded):
        table_index = ord(character) - 66 - index
        if table_index < 0 or table_index >= len(table):
            raise CryptETParseError("invalid encoded signal price")
        decoded.append(table[table_index])
    return "".join(decoded)


def source_id_from_url(url: str) -> str:
    """Produce a stable deduplication id by stripping query and fragment."""

    parsed = urlparse(str(url).strip())
    if parsed.scheme and parsed.netloc:
        return urlunparse(
            (parsed.scheme.lower(), parsed.netloc.lower(), parsed.path.rstrip("/"), "", "", "")
        )
    clean = parsed.path.rstrip("/")
    if not clean:
        raise CryptETParseError("signal URL cannot produce a source id")
    return clean


@dataclass(frozen=True, slots=True)
class _ParsedRow:
    text: str
    scripts: str


class _SignalHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.canonical_url: str | None = None
        self.card_side: Side | None = None
        self.card_state: str | None = None
        self.visible_chunks: list[str] = []
        self.rows: list[_ParsedRow] = []
        self._div_depth = 0
        self._row_level: int | None = None
        self._row_text: list[str] = []
        self._row_scripts: list[str] = []
        self._script_depth = 0

    @property
    def visible_text(self) -> str:
        return " ".join(_clean_text(chunk) for chunk in self.visible_chunks if chunk.strip())

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {key.casefold(): value or "" for key, value in attrs}
        classes = set(attributes.get("class", "").casefold().split())
        if tag.casefold() == "meta" and attributes.get("property", "").casefold() == "og:url":
            self.canonical_url = attributes.get("content") or self.canonical_url
        if "signal-card" in classes:
            if "buy" in classes:
                self.card_side = Side.LONG
            elif "sell" in classes:
                self.card_side = Side.SHORT
            if "filled" in classes:
                self.card_state = "executed"
            elif "cancelled" in classes or "canceled" in classes:
                self.card_state = "cancelled"
        if tag.casefold() == "div":
            self._div_depth += 1
            if self._row_level is None and "signal-row" in classes:
                self._row_level = self._div_depth
                self._row_text = []
                self._row_scripts = []
        if tag.casefold() == "script":
            self._script_depth += 1

    def handle_startendtag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        attributes = {key.casefold(): value or "" for key, value in attrs}
        if tag.casefold() == "meta" and attributes.get("property", "").casefold() == "og:url":
            self.canonical_url = attributes.get("content") or self.canonical_url

    def handle_endtag(self, tag: str) -> None:
        if tag.casefold() == "script" and self._script_depth:
            self._script_depth -= 1
        if tag.casefold() == "div":
            if self._row_level is not None and self._div_depth == self._row_level:
                self.rows.append(
                    _ParsedRow(
                        text=_clean_text(" ".join(self._row_text)),
                        scripts=" ".join(self._row_scripts),
                    )
                )
                self._row_level = None
                self._row_text = []
                self._row_scripts = []
            self._div_depth = max(0, self._div_depth - 1)

    def handle_data(self, data: str) -> None:
        if self._script_depth:
            if self._row_level is not None:
                self._row_scripts.append(data)
            return
        if data.strip():
            self.visible_chunks.append(data)
            if self._row_level is not None:
                self._row_text.append(data)


class _SignalLinkHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._depth = 0
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._href is not None:
            self._depth += 1
            return
        if tag.casefold() != "a":
            return
        attributes = {key.casefold(): value or "" for key, value in attrs}
        href = attributes.get("href", "")
        if "/signals/one/" in href or "/signals/last/" in href:
            self._href = href
            self._depth = 1
            self._text = []

    def handle_endtag(self, tag: str) -> None:
        if self._href is None:
            return
        self._depth -= 1
        if self._depth <= 0:
            self.links.append((self._href, " ".join(self._text)))
            self._href = None
            self._depth = 0
            self._text = []

    def handle_data(self, data: str) -> None:
        if self._href is not None and data.strip():
            self._text.append(data)


@dataclass(frozen=True, slots=True)
class _HomeSignalCard:
    href: str
    title: str
    published_at: datetime | None


class _SignalCardsHTMLParser(HTMLParser):
    """Collect latest-card links and their embedded provider UTC timestamps."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.cards: list[_HomeSignalCard] = []
        self.links: list[tuple[str, str]] = []
        self._div_depth = 0
        self._card_level: int | None = None
        self._card_href: str | None = None
        self._card_title: list[str] = []
        self._card_time: datetime | None = None
        self._anchor_href: str | None = None
        self._anchor_text: list[str] = []
        self._script_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {key.casefold(): value or "" for key, value in attrs}
        classes = set(attributes.get("class", "").casefold().split())
        lowered = tag.casefold()
        if lowered == "div":
            self._div_depth += 1
            if self._card_level is None and "signal-card" in classes:
                self._card_level = self._div_depth
                self._card_href = None
                self._card_title = []
                self._card_time = None
        if lowered == "a":
            href = attributes.get("href", "")
            if "/signals/one/" in href or "/signals/last/" in href:
                self._anchor_href = href
                self._anchor_text = []
                if self._card_level is not None and self._card_href is None:
                    self._card_href = href
        if lowered == "span" and self._card_level is not None:
            raw_datetime = attributes.get("datetime")
            parsed = _datetime_from_epoch(raw_datetime)
            if parsed is not None and self._card_time is None:
                self._card_time = parsed
        if lowered == "script":
            self._script_depth += 1

    def handle_endtag(self, tag: str) -> None:
        lowered = tag.casefold()
        if lowered == "script" and self._script_depth:
            self._script_depth -= 1
        if lowered == "a" and self._anchor_href is not None:
            title = _clean_text(" ".join(self._anchor_text))
            self.links.append((self._anchor_href, title))
            if (
                self._card_level is not None
                and self._card_href == self._anchor_href
                and title
            ):
                self._card_title = [title]
            self._anchor_href = None
            self._anchor_text = []
        if lowered == "div":
            if self._card_level is not None and self._div_depth == self._card_level:
                if self._card_href is not None:
                    self.cards.append(
                        _HomeSignalCard(
                            href=self._card_href,
                            title=_clean_text(" ".join(self._card_title)),
                            published_at=self._card_time,
                        )
                    )
                self._card_level = None
                self._card_href = None
                self._card_title = []
                self._card_time = None
            self._div_depth = max(0, self._div_depth - 1)

    def handle_data(self, data: str) -> None:
        if self._anchor_href is not None and data.strip():
            self._anchor_text.append(data)
        if self._card_level is not None and self._script_depth:
            match = re.search(r"\bhhmm\s*\(\s*(\d{9,13})\s*\)", data)
            if match and self._card_time is None:
                self._card_time = _datetime_from_epoch(match.group(1))


def _extract_pair(visible_text: str, source_url: str | None) -> str:
    match = re.search(
        r"(?<![A-Z0-9])([A-Z][A-Z0-9]{1,14})\s*[/_-]\s*([A-Z0-9]{2,14})(?![A-Z0-9])",
        visible_text,
        flags=re.IGNORECASE,
    )
    if match:
        return f"{match.group(1)}{match.group(2)}".upper()
    if source_url:
        path = urlparse(source_url).path
        match = re.search(r"/signals/(?:one|last)/([a-z0-9]+)_([a-z0-9]+)", path, re.I)
        if match:
            return f"{match.group(1)}{match.group(2)}".upper()
    raise CryptETParseError("signal pair is missing")


def _extract_side(parser: _SignalHTMLParser) -> Side:
    if parser.card_side is not None:
        return parser.card_side
    text = " ".join(row.text for row in parser.rows).casefold()
    long_markers = ("покупать", "купить", " buy ", " long ")
    short_markers = ("продавать", "продать", " sell ", " short ")
    padded = f" {text} "
    if any(marker in padded for marker in long_markers):
        return Side.LONG
    if any(marker in padded for marker in short_markers):
        return Side.SHORT
    raise CryptETParseError("signal direction is missing")


def _extract_times(rows: Iterable[_ParsedRow]) -> tuple[datetime, datetime]:
    timestamps: list[int] = []
    for row in rows:
        for raw in re.findall(r"\bhhmm\s*\(\s*(\d{9,13})\s*\)", row.scripts):
            value = int(raw)
            if value > 10_000_000_000:
                value //= 1000
            timestamps.append(value)
    if len(timestamps) < 2:
        raise CryptETParseError("signal validity timestamps are missing")
    try:
        valid_from = datetime.fromtimestamp(timestamps[0], tz=UTC)
        close_at = datetime.fromtimestamp(timestamps[1], tz=UTC)
    except (OverflowError, OSError, ValueError) as exc:
        raise CryptETParseError("signal validity timestamp is invalid") from exc
    return valid_from, close_at


def _extract_prices(rows: Iterable[_ParsedRow]) -> tuple[Decimal, Decimal, Decimal]:
    entry: Decimal | None = None
    tp: Decimal | None = None
    sl: Decimal | None = None
    unclassified: list[Decimal] = []
    for row in rows:
        value = _row_price(row)
        if value is None:
            continue
        label = row.text.casefold()
        if re.search(r"\btake\s*profit\b|\btp\b", label):
            tp = value
        elif re.search(r"\bstop\s*loss\b|\bsl\b", label):
            sl = value
        elif any(
            marker in label
            for marker in (
                "покупайте за",
                "продавайте за",
                "купить за",
                "продать за",
                "buy at",
                "sell at",
                "entry",
                "вход",
            )
        ):
            entry = value
        else:
            unclassified.append(value)

    # The current card always orders its three price rows as entry, TP, SL.
    for name in ("entry", "tp", "sl"):
        if locals()[name] is None and unclassified:
            value = unclassified.pop(0)
            if name == "entry":
                entry = value
            elif name == "tp":
                tp = value
            else:
                sl = value
    if entry is None or tp is None or sl is None:
        raise CryptETParseError("one or more signal prices are missing")
    return entry, tp, sl


def _row_price(row: _ParsedRow) -> Decimal | None:
    encoded_match = re.search(
        r"\bf\s*\(\s*(['\"])(.*?)\1\s*\)", row.scripts, flags=re.DOTALL
    )
    if encoded_match:
        return _decimal_price(decode_cryptet_value(encoded_match.group(2)))
    if re.search(r"\bhhmm\s*\(", row.scripts):
        return None
    numeric_matches = re.findall(r"(?<!\w)(\d+(?:[.,]\d+)?)(?!\w)", row.text)
    if not numeric_matches:
        return None
    try:
        return _decimal_price(numeric_matches[-1])
    except CryptETParseError:
        return None


def _decimal_price(value: str) -> Decimal:
    clean = html.unescape(value).strip().replace(" ", "")
    if "," in clean and "." in clean:
        if clean.rfind(",") > clean.rfind("."):
            clean = clean.replace(".", "").replace(",", ".")
        else:
            clean = clean.replace(",", "")
    else:
        clean = clean.replace(",", ".")
    if not re.fullmatch(r"\d+(?:\.\d+)?", clean):
        raise CryptETParseError("signal price has an invalid format")
    try:
        result = Decimal(clean)
    except InvalidOperation as exc:
        raise CryptETParseError("signal price is invalid") from exc
    if not result.is_finite() or result <= 0:
        raise CryptETParseError("signal price must be positive")
    return result


def _normalize_source_url(value: str | None) -> str | None:
    if not value:
        return None
    parsed = urlparse(value)
    if not parsed.scheme or not parsed.netloc:
        return None
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", "", ""))


def _repair_xml_named_entities(value: str) -> str:
    reserved = {"amp", "lt", "gt", "quot", "apos"}

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name in reserved:
            return match.group(0)
        replacement = html5.get(f"{name};")
        return replacement if replacement is not None else match.group(0)

    return re.sub(r"&([A-Za-z][A-Za-z0-9]+);", replace, value)


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].casefold()


def _child_text(element: ET.Element, names: set[str]) -> str | None:
    for child in element:
        if _local_name(child.tag) in names and child.text and child.text.strip():
            return child.text.strip()
    return None


def _entry_link(entry: ET.Element) -> str | None:
    for child in entry:
        if _local_name(child.tag) != "link":
            continue
        href = child.attrib.get("href")
        relation = child.attrib.get("rel", "alternate")
        if href and relation in {"alternate", ""}:
            return href.strip()
        if child.text and child.text.strip():
            return child.text.strip()
    return None


def _parse_feed_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _datetime_from_signal_path(path: str) -> datetime | None:
    match = re.search(
        r"/signals/one/[a-z0-9]+_[a-z0-9]+/(\d{4})/(\d{2})/(\d{2})/(\d{4})(?:/|$)",
        path,
        flags=re.IGNORECASE,
    )
    if not match:
        return None
    try:
        hour_minute = match.group(4)
        return datetime(
            int(match.group(1)),
            int(match.group(2)),
            int(match.group(3)),
            int(hour_minute[:2]),
            int(hour_minute[2:]),
            tzinfo=UTC,
        )
    except ValueError:
        return None


def _datetime_from_epoch(value: str | None) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        timestamp = int(str(value).strip())
        if timestamp > 10_000_000_000:
            timestamp //= 1000
        return datetime.fromtimestamp(timestamp, tz=UTC)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _clean_text(value: str) -> str:
    return " ".join(html.unescape(value).split())


__all__ = [
    "CryptETClient",
    "CryptETError",
    "CryptETNetworkError",
    "CryptETParseError",
    "DEFAULT_BASE_URL",
    "DEFAULT_RSS_URL",
    "DiscoveryResult",
    "SignalFailure",
    "SignalLifecycle",
    "SignalReference",
    "decode_cryptet_value",
    "discover_signal_urls",
    "parse_rss",
    "parse_signal_references_html",
    "parse_signal_html",
    "parse_signal_lifecycle_html",
    "source_id_from_url",
]
