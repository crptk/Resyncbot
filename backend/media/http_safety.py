"""SSRF-safe URL validation and bounded streaming HTTP downloads."""

from __future__ import annotations

import ipaddress
import socket
from pathlib import Path
from urllib.parse import urlparse

import requests

from config import Config

ALLOWED_SCHEMES = {"http", "https"}


def validate_public_url(url: str) -> str:
    """Validate that a URL uses http(s) and does not resolve to private/loopback/metadata IPs."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in ALLOWED_SCHEMES or not parsed.hostname:
        raise ValueError("Invalid URL scheme or missing hostname")

    host = parsed.hostname.lower()
    if host in {"localhost", "metadata.google.internal"}:
        raise ValueError("Blocked internal hostname")

    try:
        ip = ipaddress.ip_address(host)
        addrs = [ip]
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, None)
            addrs = [ipaddress.ip_address(info[4][0]) for info in infos]
        except socket.gaierror as e:
            raise ValueError(f"Could not resolve hostname: {host}") from e

    for addr in addrs:
        if (
            addr.is_private
            or addr.is_loopback
            or addr.is_link_local
            or addr.is_multicast
            or addr.is_reserved
            or addr.is_unspecified
        ):
            raise ValueError(f"Blocked non-public IP address: {addr}")

    return url.strip()


def safe_download_to_path(
    url: str,
    dest: Path,
    *,
    max_bytes: int | None = None,
    timeout: int = 30,
) -> int:
    """Stream-download a public URL to disk with SSRF check, timeout, and max-size cap."""
    clean_url = validate_public_url(url)
    limit = max_bytes if max_bytes is not None else Config.MAX_FILE_SIZE
    dest.parent.mkdir(parents=True, exist_ok=True)

    total = 0
    try:
        with requests.get(clean_url, stream=True, timeout=timeout) as resp:
            resp.raise_for_status()
            with dest.open("wb") as out:
                for chunk in resp.iter_content(chunk_size=1024 * 1024):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > limit:
                        raise ValueError(f"Download exceeds limit of {limit} bytes")
                    out.write(chunk)
    except Exception:
        dest.unlink(missing_ok=True)
        raise

    return total
