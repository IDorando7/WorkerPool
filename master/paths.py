"""Deterministic disk-path generation for ranked links.

These helpers turn a ranked site URL into a stable, filesystem-safe path under a
configurable output base. The path is a pure function of its inputs, so re-running
the crawler with the same configuration always yields the same path.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

# Characters allowed verbatim in a filesystem-safe host/slug token.
_UNSAFE_CHARS = re.compile(r"[^a-z0-9.-]+")


def _slugify(value: str) -> str:
    """Lowercase ``value`` and replace any char outside ``[a-z0-9.-]`` with ``_``."""
    return _UNSAFE_CHARS.sub("_", value.lower())


def host_of(url: str) -> str:
    """Return the lowercased host of ``url``, without a leading ``www.``.

    Uses :func:`urllib.parse.urlparse` to extract the network location. When the
    URL has no host (e.g. a bare string with no scheme), the whole input is
    slugified into a filesystem-safe token instead.

    Examples:
        ``host_of("https://google.com")`` -> ``"google.com"``
        ``host_of("https://www.Example.COM/path")`` -> ``"example.com"``
    """
    host = urlparse(url).hostname
    if not host:
        return _slugify(url)
    host = host.lower()
    if host.startswith("www."):
        host = host[len("www."):]
    return host


def disk_path_for(out_base: str, country: str, position: int, url: str) -> str:
    """Return a deterministic storage path for a ranked link.

    The path has the shape ``{out_base}/{country}/{position:02d}_{host}.html`` and
    is built as a plain string with forward slashes so the result is identical on
    any operating system.

    Example:
        ``disk_path_for("downloads", "ro", 1, "https://google.com")``
        -> ``"downloads/ro/01_google.com.html"``
    """
    host = host_of(url)
    return f"{out_base}/{country}/{position:02d}_{host}.html"
