"""Bounded HTTPS reads for explicitly configured pack subscriptions."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import urlsplit

import httpx

from domain.packs.format import PackError
from domain.packs.index import validate_https_url


class PackUnavailable(PackError):
    """A temporary network failure, which does not invalidate the last update."""


async def _public_address(host: str) -> str:
    infos = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    addresses = [ipaddress.ip_address(info[4][0]) for info in infos]
    if not addresses:
        raise PackUnavailable("The index or pack host could not be reached.")
    for address in addresses:
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        if not address.is_global or address.is_multicast or address.is_reserved:
            raise PackError("The index and packs must use public HTTPS hosts.")
    return str(addresses[0])


async def download_pack_document(url: str, limit: int) -> bytes:
    parts = urlsplit(validate_https_url(url))
    host = parts.hostname
    assert host is not None
    try:
        async with asyncio.timeout(10):
            address = await _public_address(host)
            authority = f"[{address}]" if ":" in address else address
            target = parts._replace(netloc=authority).geturl()
            async with (
                httpx.AsyncClient(trust_env=False, follow_redirects=False) as client,
                client.stream(
                    "GET",
                    target,
                    headers={"Host": parts.netloc, "Accept-Encoding": "identity"},
                    extensions={"sni_hostname": host},
                ) as response,
            ):
                if response.is_redirect:
                    raise PackError("The index or pack attempted a redirect.")
                if response.status_code != 200:
                    raise PackUnavailable("The index or pack host did not return the document.")
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise PackError("The index or pack returned an unsupported encoding.")
                body = bytearray()
                async for chunk in response.aiter_raw(chunk_size=64 * 1024):
                    if len(body) + len(chunk) > limit:
                        raise PackError("The index or pack exceeds its expected size.")
                    body.extend(chunk)
                return bytes(body)
    except (OSError, httpx.HTTPError, TimeoutError):
        raise PackUnavailable("The index or pack host could not be reached.") from None
