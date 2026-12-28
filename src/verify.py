"""Check a proposed statement against its source page with deterministic rules. No LLM.

The page must be reachable now and contain the quote word for word. It should also name the
company. Anything that code can't settle is marked needs_review for a person.

The URL and the page are untrusted. Only public addresses on port 443 are contacted, and every
redirect is checked again. Page text is only compared here: it is never run or copied into a
reason. second_check.py later shows it to a model, as data.

Passing does not show who said the quote or what they meant. A person still checks that.
"""

import calendar
import codecs
import http.client
import ipaddress
import re
import socket
import ssl
import threading
import time
import unicodedata
import zlib
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from enum import StrEnum
from html.parser import HTMLParser
from urllib.parse import quote as percent_encode
from urllib.parse import urljoin, urlsplit

from src import config
from src.collect_edgar import clean_line
from src.common import LEGAL_SUFFIXES, InvalidUrlError, on_domain, parse_url
from src.match import Statement
from src.robots import robots_allow

HTTPS_PORT = 443
READ_CHUNK_BYTES = 65_536
REDIRECT_CODES = (301, 302, 303, 307, 308)
HTML_TYPES = ("text/html", "application/xhtml+xml")
PDF_TYPES = ("application/pdf", "application/x-pdf")
# Python's names for the encodings accepted. Browsers read the last three as cp1252.
CHARSETS = {"utf-8": "utf-8", "ascii": "cp1252", "iso8859-1": "cp1252", "cp1252": "cp1252"}
META_CHARSET = re.compile(rb"<meta[^>]{0,200}?charset\s*=\s*[\"']?\s*([\w-]{1,40})", re.IGNORECASE)
META_SEARCH_BYTES = 1_024

# Never contacted. Listed in full because Python's is_global accepts some of them, such as
# multicast and NAT64, and its answers change between versions.
BLOCKED_NETWORKS = tuple(
    ipaddress.ip_network(network)
    for network in (
        "0.0.0.0/8",  # "This" network
        "10.0.0.0/8",  # Private
        "100.64.0.0/10",  # Carrier-grade NAT
        "127.0.0.0/8",  # Loopback
        "168.63.129.16/32",  # Azure's internal service, which GitHub's runners can reach
        "169.254.0.0/16",  # Link-local, including cloud metadata at 169.254.169.254
        "172.16.0.0/12",  # Private
        "192.0.0.0/24",  # Protocol assignments
        "192.0.2.0/24",  # Documentation
        "192.88.99.0/24",  # Old 6to4 relays
        "192.168.0.0/16",  # Private
        "198.18.0.0/15",  # Benchmarking
        "198.51.100.0/24",  # Documentation
        "203.0.113.0/24",  # Documentation
        "224.0.0.0/4",  # Multicast
        "240.0.0.0/4",  # Reserved, and broadcast
        # Public IPv6 addresses are all in 2000::/3. The next three cover everything else.
        "::/3",  # Loopback, unspecified, IPv4-mapped, NAT64, discard
        "4000::/2",  # Reserved
        "8000::/1",  # Private, link-local, site-local, multicast
        "2001::/23",  # Protocol assignments, including Teredo
        "2001:db8::/32",  # Documentation
        "2002::/16",  # 6to4, which can hold a private IPv4 address
        "3fff::/20",  # Documentation
    )
)

# Content that a reader doesn't see.
SKIPPED_TAGS = frozenset(("script", "style", "template", "noscript"))
# Tags that don't interrupt a sentence. Any other tag ends the block of text.
INLINE_TAGS = frozenset(
    """
    a abbr acronym b bdi bdo big cite code data del dfn em font i img ins kbd label mark q s
    samp small span strike strong sub sup time tt u var wbr
    """.split()
)

PLAIN_CHARACTERS = str.maketrans(
    dict.fromkeys("\u2018\u2019\u201a\u201b", "'")
    | dict.fromkeys("\u201c\u201d\u201e\u201f", '"')
    | dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63\uff0d", "-")
)
# Initials such as U.S. or L.L.C.
INITIALS = re.compile(r"(?<!\w)\w(?:\.\w)+(?!\w)\.?")
NAME_WORD = re.compile(r"[^\W_]+")


class Status(StrEnum):
    # Every check passed.
    VERIFIED = "verified"
    # The quote is not on the page, or the safety rules refused the URL.
    FAILED = "failed"
    # No complete, readable page could be fetched, so nothing was checked.
    UNREACHABLE = "unreachable"
    # A person must decide. The reason says what code could not settle.
    NEEDS_REVIEW = "needs_review"


@dataclass(frozen=True)
class Verification:
    """The result of checking one statement."""

    statement: Statement
    status: Status
    # Empty only when verified.
    reason: str
    # Where the page was found, after any redirects. None if no page was read.
    final_url: str | None
    checked_at: datetime
    # Whether the page shows the statement's date. None if no page's text was read.
    has_statement_date: bool | None = None
    # The page's text, for the second check. Empty if there was none to read.
    text: str = field(default="", repr=False)


@dataclass(frozen=True)
class Page:
    """A fetched page. The text is None for a PDF, which is not read."""

    url: str
    html: str | None


class RefusedError(Exception):
    """The URL, or one it redirects to, is not safe or allowed to fetch."""


class UnreachableError(Exception):
    """No complete, readable page could be fetched."""


class TemporaryError(UnreachableError):
    """A failure that may go away, so one more attempt is worthwhile."""


# Fetching


def check_page_url(url: str) -> str:
    """Return the hostname of an https URL that is allowed to be fetched."""
    try:
        _, host = parse_url(url)
    except InvalidUrlError as error:
        raise RefusedError(str(error)) from error
    if on_domain(host, config.MATCH_BLOCKED_DOMAINS):
        raise RefusedError("URL is social media")
    if on_domain(host, config.NO_FETCH_DOMAINS):
        raise RefusedError("URL is on a site that this project never reads")
    return host


def is_public(address: str) -> bool:
    """Return whether an IP address is on the public internet."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return ip.is_global and not any(ip in network for network in BLOCKED_NETWORKS)


def resolve(host: str, timeout: float) -> list[str]:
    """Return a host's addresses, IPv4 first. One that isn't public refuses the whole host."""
    answers: list[str] = []

    def look_up() -> None:
        try:
            found = socket.getaddrinfo(host, HTTPS_PORT, type=socket.SOCK_STREAM)
        except (OSError, UnicodeError):
            return
        answers.extend(str(address[0]) for *_, address in found)

    # getaddrinfo has no timeout of its own, so it runs in a thread that can be abandoned.
    thread = threading.Thread(target=look_up, daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        raise TemporaryError("DNS lookup timed out")
    if not answers:
        raise TemporaryError("DNS lookup found no address")
    if not all(is_public(address) for address in answers):
        raise RefusedError("host has an address that is not public")
    return sorted(dict.fromkeys(answers), key=lambda address: ":" in address)


class Deadline:
    """The time left for one whole check."""

    def __init__(self, seconds: float) -> None:
        self._end = time.monotonic() + seconds

    def left(self) -> float:
        return self._end - time.monotonic()

    def step(self) -> float:
        """Return the timeout for one network step, or raise if no time is left."""
        left = self.left()
        if left <= 0:
            raise UnreachableError("page took too long")
        return min(left, config.VERIFY_TIMEOUT_SECONDS)


class PinnedConnection(http.client.HTTPConnection):
    """An https connection to addresses that were already checked.

    It never looks the host up again, so a DNS change can't redirect it. The certificate is
    still checked against the hostname. Proxy settings are not used.
    """

    default_port = HTTPS_PORT

    def __init__(
        self, host: str, addresses: list[str], context: ssl.SSLContext, deadline: Deadline
    ) -> None:
        super().__init__(host, HTTPS_PORT)
        self._addresses = addresses
        self._context = context
        self._deadline = deadline
        self._socket: socket.socket | None = None
        self._aborted = False

    def connect(self) -> None:
        plain = self._connect_plain()
        self._socket = plain
        # The handshake is a separate step so that abort() can interrupt it.
        secure = self._context.wrap_socket(
            plain, server_hostname=self.host, do_handshake_on_connect=False
        )
        self._socket = secure
        if self._aborted:
            raise TimeoutError
        secure.do_handshake()
        self.sock = secure

    def _connect_plain(self) -> socket.socket:
        failure = OSError("no address")
        for address in self._addresses:
            try:
                return socket.create_connection((address, HTTPS_PORT), self._deadline.step())
            except OSError as error:
                failure = error
        raise failure

    def abort(self) -> None:
        """Stop any read in progress. Safe to call from another thread."""
        self._aborted = True
        if self._socket:
            try:
                # The plain method, because SSLSocket's own would switch off decryption.
                socket.socket.shutdown(self._socket, socket.SHUT_RDWR)
            except OSError:
                pass  # Already closed.

    def close(self) -> None:
        super().close()
        if self._socket:
            self._socket.close()


def default_context() -> ssl.SSLContext:
    context = ssl.create_default_context()
    context.set_alpn_protocols(["http/1.1"])
    return context


ROBOTS_REFUSED = "robots.txt does not allow us"
ROBOTS_UNREADABLE = "robots.txt could not be read"
# The robots.txt of each news outlet that this run has read.
ROBOTS_CACHE: dict[str, str] = {}
# Why an outlet's robots.txt could not be read, and how often this run may still ask for it.
ROBOTS_FAILED: dict[str, tuple[str, int]] = {}


class PageClient:
    """Fetches one page at a time, within limits on addresses, size and time.

    A news outlet's robots.txt is read first, and a page that it doesn't allow is not fetched.
    """

    def __init__(self, context: ssl.SSLContext | None = None) -> None:
        self._context = context or default_context()

    def get(self, url: str) -> Page:
        """Return the page at a URL, retrying a temporary failure if there is time."""
        return self._fetch(url, is_robots=False)

    def _check_robots(self, url: str, host: str) -> None:
        """Refuse a news outlet's page unless its robots.txt lets us read it."""
        if not on_domain(host, config.MAJOR_OUTLETS):
            return
        if host not in ROBOTS_CACHE:
            ROBOTS_CACHE[host] = self._read_rules(host)
        if not robots_allow(ROBOTS_CACHE[host], url):
            raise RefusedError(ROBOTS_REFUSED)

    def _read_rules(self, host: str) -> str:
        """Return an outlet's robots.txt. Without it, no page there may be read.

        A temporary failure must not lose every other page of the outlet, so it is asked for
        again with the next page, a few times per run. Any other failure is final.
        """
        reason, tries = ROBOTS_FAILED.get(host, ("", config.ROBOTS_MAX_TRIES))
        if tries:
            try:
                text = self._fetch(f"https://{host}/robots.txt", is_robots=True).html or ""
                # A web page here is a bot check or an error page, not a set of rules.
                if not text.lstrip("\ufeff \r\n\t").startswith("<"):
                    return text
                reason, tries = "it is a web page", 0
            except TemporaryError as error:
                reason, tries = str(error), tries - 1
            except (RefusedError, UnreachableError) as error:
                reason, tries = str(error), 0
            ROBOTS_FAILED[host] = reason, tries
        raise UnreachableError(f"{ROBOTS_UNREADABLE}: {reason}")

    def _fetch(self, url: str, is_robots: bool) -> Page:
        deadline = Deadline(config.VERIFY_TOTAL_SECONDS)
        attempt = 1
        while True:
            try:
                return self._follow(url, deadline, is_robots)
            except TemporaryError:
                no_time = deadline.left() <= config.VERIFY_BACKOFF_SECONDS
                if attempt >= config.VERIFY_MAX_ATTEMPTS or no_time:
                    raise
            attempt += 1
            time.sleep(config.VERIFY_BACKOFF_SECONDS)

    def _follow(self, url: str, deadline: Deadline, is_robots: bool) -> Page:
        most = config.ROBOTS_MAX_REDIRECTS if is_robots else config.VERIFY_MAX_REDIRECTS
        for _ in range(most + 1):
            if not is_robots:
                # Every address on the way is checked.
                self._check_robots(url, check_page_url(url))
            found = self._request(url, deadline, is_robots)
            if isinstance(found, Page):
                return found
            url = found
        raise UnreachableError(f"more than {most} redirects")

    def _request(self, url: str, deadline: Deadline, is_robots: bool) -> Page | str:
        """Return the page, or the URL that it redirects to."""
        host = check_page_url(url)
        addresses = resolve(host, deadline.step())
        connection = PinnedConnection(host, addresses, self._context, deadline)
        # Socket timeouts restart with every byte. This stops a server that sends them slowly.
        timer = threading.Timer(max(deadline.left(), 0), connection.abort)
        timer.daemon = True
        timer.start()
        try:
            parts = urlsplit(url)
            target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
            headers = {
                "User-Agent": config.VERIFY_USER_AGENT,
                "Accept": "text/plain, */*;q=0.1" if is_robots else ", ".join(HTML_TYPES),
                "Accept-Encoding": "identity",
                "Connection": "close",
            }
            connection.request("GET", target, headers=headers)
            with connection.getresponse() as response:
                deadline.step()  # The timer can make cut headers look like complete ones.
                read = _read_robots if is_robots else _read_response
                return read(response, url, deadline)
        except (OSError, http.client.HTTPException) as error:
            deadline.step()  # Out of time is the real reason if the timer caused this.
            if isinstance(error, ssl.SSLCertVerificationError):
                raise UnreachableError("certificate is not valid") from error
            # The error's own text can hold data from the server.
            raise TemporaryError(f"connection failed: {type(error).__name__}") from error
        finally:
            timer.cancel()
            connection.close()


def _read_response(response: http.client.HTTPResponse, url: str, deadline: Deadline) -> Page | str:
    if response.status in REDIRECT_CODES:
        return _redirect_target(response.headers.get("Location"), url)
    if response.status == 429 or response.status >= 500:
        raise TemporaryError(f"HTTP {response.status}")
    if response.status != 200:
        raise UnreachableError(f"HTTP {response.status}")
    content_type = response.headers.get_content_type()
    if "Content-Type" in response.headers and content_type in PDF_TYPES:
        return Page(url, None)
    if "Content-Type" not in response.headers or content_type not in HTML_TYPES:
        raise UnreachableError("content type is not HTML or PDF")
    if response.headers.get("Content-Encoding", "identity").strip().lower() != "identity":
        raise UnreachableError("page is compressed, which was not requested")
    body = _read_body(response, deadline)
    if body.startswith(b"%PDF-"):
        return Page(url, None)
    return Page(url, decode(body, response.headers.get_content_charset()))


def _read_robots(response: http.client.HTTPResponse, url: str, deadline: Deadline) -> Page | str:
    """Return the rules. A site without the file has no rules. A site that refuses it might."""
    if response.status in REDIRECT_CODES:
        return _redirect_target(response.headers.get("Location"), url)
    if response.status == 429 or response.status >= 500:
        raise TemporaryError(f"HTTP {response.status}")
    if 400 <= response.status < 500 and response.status not in (401, 403):
        return Page(url, "")
    if response.status != 200:
        raise UnreachableError(f"HTTP {response.status}")
    body = _read_body(response, deadline)
    encoding = response.headers.get("Content-Encoding", "identity").strip().lower()
    if encoding in ("gzip", "x-gzip", "deflate"):  # Some sites send it although we don't ask.
        body = _decompress(body)
    elif encoding != "identity":
        raise UnreachableError("it has an unsupported compression")
    return Page(url, body.decode("utf-8", "replace"))


def _decompress(body: bytes) -> bytes:
    """Return a gzip or zlib body in full, or raise. Rules cut short could miss one against us."""
    reader = zlib.decompressobj(zlib.MAX_WBITS | 32)  # Finds out which of the two it is.
    try:
        text = reader.decompress(body, config.VERIFY_MAX_BYTES)
    except zlib.error as error:
        raise UnreachableError("its compression is damaged") from error
    if not reader.eof or reader.unused_data:
        raise UnreachableError("its compressed text is too long or cut short")
    return text


def _redirect_target(location: str | None, url: str) -> str:
    if not location:
        raise UnreachableError("redirect has no address")
    # http.client reads headers as Latin-1, so this restores the bytes that were sent.
    # A backslash is kept, so that check_page_url refuses it.
    encoded = percent_encode(location, safe="%/:?#[]@!$&'()*+,;=\\", encoding="latin-1")
    try:
        return urljoin(url, encoded)
    except ValueError as error:
        raise RefusedError("redirect address is not valid") from error


def _read_body(response: http.client.HTTPResponse, deadline: Deadline) -> bytes:
    """Return the whole body. A page that is too long or cut short is never used in part."""
    too_big = f"page is over {config.VERIFY_MAX_BYTES} bytes"
    length = response.headers.get("Content-Length", "")
    expected = int(length) if re.fullmatch(r"[0-9]{1,15}", length) else None
    if expected is not None and expected > config.VERIFY_MAX_BYTES:
        raise UnreachableError(too_big)
    body = bytearray()
    while chunk := response.read1(READ_CHUNK_BYTES):
        body += chunk
        if len(body) > config.VERIFY_MAX_BYTES:
            raise UnreachableError(too_big)
        deadline.step()
    deadline.step()  # The timer can make a cut connection look like the end of the page.
    if expected is not None and len(body) < expected and not response.chunked:
        raise TemporaryError("page was cut short")
    return bytes(body)


# Reading HTML


def decode(body: bytes, charset: str | None) -> str:
    """Decode a page using its byte order mark, header or meta tag, or else as UTF-8."""
    if body.startswith(codecs.BOM_UTF8):
        return body.decode("utf-8-sig", "replace")
    if not charset and (declared := META_CHARSET.search(body[:META_SEARCH_BYTES])):
        charset = declared[1].decode("ascii", "replace")
    try:
        name = codecs.lookup(charset or "utf-8").name
    except (LookupError, ValueError):
        name = ""
    if name not in CHARSETS:
        raise UnreachableError("page uses an unsupported text encoding")
    return body.decode(CHARSETS[name], "replace")


class _TextReader(HTMLParser):
    """Collects visible text in blocks, so that a quote can't be pieced together from two."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[str] = []
        self.titles: list[str] = []
        self._block: list[str] = []
        self._in_title = False
        self._skipped_tag = ""
        self._skipped_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._skipped_tag:
            self._skipped_depth += tag == self._skipped_tag
        elif tag in SKIPPED_TAGS:
            self.end_block()
            self._skipped_tag, self._skipped_depth = tag, 1
        elif tag == "br":
            self._block.append(" ")
        elif tag not in INLINE_TAGS:
            self.end_block()
            self._in_title = tag == "title"

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # HTML ignores the slash in a tag such as <script/>, so what follows is still inside.
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if self._skipped_tag:
            self._skipped_depth -= tag == self._skipped_tag
            if not self._skipped_depth:
                self._skipped_tag = ""
        elif tag not in INLINE_TAGS and tag != "br":
            self.end_block()
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if not self._skipped_tag:
            self._block.append(data)

    def end_block(self) -> None:
        text = normalize("".join(self._block))
        self._block.clear()
        if text:
            (self.titles if self._in_title else self.blocks).append(text)


def read_text(html: str) -> tuple[str, str]:
    """Return a page's normalized body text and title, with one block of text per line."""
    reader = _TextReader()
    try:
        reader.feed(html)
        reader.close()
    except (AssertionError, ValueError) as error:  # HTMLParser raises these on some bad markup.
        raise UnreachableError("HTML could not be read") from error
    reader.end_block()
    return "\n".join(reader.blocks), "\n".join(reader.titles)


def normalize(text: str) -> str:
    """Make whitespace, quote marks and dashes uniform, and drop invisible characters."""
    return clean_line(unicodedata.normalize("NFC", text).translate(PLAIN_CHARACTERS))


# Checking


def has_quote(quote: str, text: str) -> bool:
    """Return whether the exact words are in one block of normalized text."""
    quote = normalize(quote)
    if not quote:
        return False
    # Whole words only. "We can" must not match "We can't".
    before = r"(?<!\w)(?<!\w')" if re.match(r"\w", quote) else ""
    after = r"(?!'?\w)" if re.search(r"\w$", quote) else ""
    return re.search(before + re.escape(quote) + after, text) is not None


def _plain_name(text: str) -> str:
    joined = INITIALS.sub(lambda match: match[0].replace(".", ""), text)
    return joined.replace("&", " and ")


def has_company(company: str, text: str) -> bool:
    """Return whether the full name, without a legal ending such as Inc, is in the text."""
    words = NAME_WORD.findall(_plain_name(normalize(company)))
    while len(words) > 1 and words[-1].lower() in LEGAL_SUFFIXES:
        words.pop()
    if not words:
        return False
    name = r"[^\w\n]{1,3}".join(re.escape(word) for word in words)
    found = re.finditer(rf"(?<!\w){name}(?!\w)", _plain_name(text), re.IGNORECASE)
    if len(words) > 1 or words[0].isdigit():
        return any(found)
    # A one-word name can be an ordinary word: "Target", but not "our target".
    return any(match[0] != match[0].lower() for match in found)


def has_date(day: date, text: str, html: str) -> bool:
    """Look for the date in the text as people write it, or in the page's own data."""
    if f"{day}" in html:
        return True
    month = calendar.month_name[day.month]
    names = rf"(?:{month}|{month[:3]}\.?|{month[:4]}\.?)"
    number = rf"0?{day.day}"
    forms = (
        rf"\b{names} {number}(?:st|nd|rd|th)?,? {day.year}\b",
        rf"\b{number}(?:st|nd|rd|th)? {names},? {day.year}\b",
        rf"\b0?{day.month}/{number}/{day.year}\b",
    )
    return any(re.search(form, text, re.IGNORECASE) for form in forms)


def same_domain(first: str, second: str) -> bool:
    """Return whether two hosts match, ignoring www, or one is a subdomain of the other.

    Two different subdomains, such as news. and ir., count as different. Telling whether they
    share an owner would need a list of public suffixes.
    """
    first, second = first.removeprefix("www."), second.removeprefix("www.")
    return first == second or first.endswith(f".{second}") or second.endswith(f".{first}")


def check_page(statement: Statement, page: Page) -> tuple[Status, str]:
    """Return the status and reason for a page that was fetched."""
    doubts: list[str] = []
    if not same_domain(check_page_url(statement.url), check_page_url(page.url)):
        doubts.append("page redirected to a different domain")
    if page.html is None:
        doubts.append("source is a PDF, so nothing in it was checked")
    else:
        body, title = read_text(page.html)
        if not has_quote(statement.quote, body):
            return Status.FAILED, "quote is not on the page"
        if not has_company(statement.event.company, f"{title}\n{body}"):
            doubts.append("company name is not on the page")
    return (Status.NEEDS_REVIEW, "; ".join(doubts)) if doubts else (Status.VERIFIED, "")


def verify(statement: Statement, client: PageClient | None = None) -> Verification:
    """Fetch a statement's page and check it. The caller decides what to do with the result."""
    client = client or PageClient()
    checked_at = datetime.now(UTC)
    final_url = None
    date_found = None
    text = ""
    try:
        page = client.get(statement.url)
        final_url = page.url
        status, reason = check_page(statement, page)
        if page.html is not None:
            text = "\n".join(read_text(page.html))
            date_found = has_date(statement.statement_date, text, page.html)
    except RefusedError as error:
        status, reason = Status.FAILED, str(error)
    except UnreachableError as error:
        status, reason = Status.UNREACHABLE, str(error)
    return Verification(statement, status, reason, final_url, checked_at, date_found, text)
