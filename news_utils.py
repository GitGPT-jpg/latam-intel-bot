"""Pure, offline validation and normalization helpers for news records."""

import ipaddress
import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import unquote_plus, urlsplit, urlunsplit


TRACKING_PARAMETERS = frozenset({
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "utm_id", "utm_source_platform", "utm_creative_format", "utm_marketing_tactic",
    "gclid", "dclid", "fbclid", "msclkid", "mc_cid", "mc_eid", "igshid",
})
PRIVATE_HOST_SUFFIXES = (
    "localhost", "local", "internal", "intranet", "corp", "lan", "home",
    "localdomain", "test", "invalid", "example", "onion", "arpa",
)
FUTURE_TOLERANCE = timedelta(minutes=5)
_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_ISO_TIMESTAMP = re.compile(
    r"\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}"
    r"(?::\d{2}(?:[.,]\d+)?)?(?:[Zz]|[+-]\d{2}:?\d{2})?"
)


def normalize_news_url(value: object) -> str | None:
    """Return a canonical public HTTP(S) URL, or None.

    This is syntactic validation, not DNS resolution or a redirect/SSRF check.
    Only allowlisted tracking parameters and fragments are removed. All other
    query components retain their exact encoding, order and repeated values.
    """
    if not isinstance(value, str):
        return None
    value = value.strip()
    if (
        not value
        or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value)
        or "\\" in value
        or re.search(r"%(?![0-9a-fA-F]{2})", value)
    ):
        return None
    try:
        parts = urlsplit(value)
        scheme = parts.scheme.lower()
        if scheme not in ("http", "https") or not parts.netloc:
            return None
        if parts.username is not None or parts.password is not None:
            return None
        host = parts.hostname
        port = parts.port
        if not host or "%" in host or parts.netloc.endswith(":") or port == 0:
            return None
        if parts.netloc.startswith("["):
            # urlsplit accepts junk after a closing IPv6 bracket; do not
            # silently canonicalize a malformed authority into a valid URL.
            authority_tail = parts.netloc.partition("]")[2]
            if authority_tail and not re.fullmatch(r":\d+", authority_tail):
                return None
        host = host.removesuffix(".").encode("idna").decode("ascii").lower()
        if not host:
            return None
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            # Reject single-label/internal hosts and alternative numeric IP
            # spellings that some clients resolve to private addresses.
            labels = host.split(".")
            if (
                len(labels) < 2
                or len(host) > 253
                or any(not _HOST_LABEL.fullmatch(label) for label in labels)
                or labels[-1].isdigit()
                or all(re.fullmatch(r"(?:\d+|0x[0-9a-f]+)", label)
                       for label in labels)
                or any(host == suffix or host.endswith("." + suffix)
                       for suffix in PRIVATE_HOST_SUFFIXES)
            ):
                return None
        else:
            public_address = getattr(address, "ipv4_mapped", None) or address
            if not public_address.is_global or public_address.is_multicast:
                return None
            host = address.compressed
            if address.version == 6:
                host = f"[{host}]"
        if port is not None and port != (443 if scheme == "https" else 80):
            host = f"{host}:{port}"
        query = "&".join(
            component for component in parts.query.split("&")
            if unquote_plus(component.partition("=")[0]).lower()
            not in TRACKING_PARAMETERS
        )
        return urlunsplit((scheme, host, parts.path or "/", query, ""))
    except (ValueError, UnicodeError):
        return None


def as_utc(value: datetime) -> datetime:
    """Treat legacy naive timestamps as UTC; convert aware ones to UTC."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def parse_published_at(value: object) -> datetime | None:
    """Parse ISO (including offsets), RFC2822 or GDELT into aware UTC.

    Offset-free ISO timestamps remain supported as UTC for existing collectors.
    Missing, date-only, malformed and unsupported values are not publication
    timestamps and never fall back to collection time.
    """
    try:
        if isinstance(value, datetime):
            return as_utc(value)
        if not isinstance(value, str) or not value.strip():
            return None
        value = value.strip()
        if re.fullmatch(r"\d{8}T\d{6}Z", value):
            return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(
                tzinfo=timezone.utc
            )
        if _ISO_TIMESTAMP.fullmatch(value):
            offset = re.search(r"[+-](\d{2}):?(\d{2})$", value)
            if offset and (
                int(offset.group(1)) > 23 or int(offset.group(2)) > 59
            ):
                return None
            return as_utc(datetime.fromisoformat(
                value.replace("t", "T").replace("z", "+00:00").replace("Z", "+00:00")
            ))
        return as_utc(parsedate_to_datetime(value))
    except (TypeError, ValueError, OverflowError):
        return None


def published_within(
    value: object, from_dt: datetime, *, now: datetime | None = None
) -> bool:
    """Include only parsed dates in [from_dt, now + five minutes]."""
    published = parse_published_at(value)
    now = as_utc(now if now is not None else datetime.now(timezone.utc))
    return (
        published is not None
        and as_utc(from_dt) <= published <= now + FUTURE_TOLERANCE
    )
