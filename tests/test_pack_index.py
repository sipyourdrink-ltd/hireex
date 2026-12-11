"""Signed index fetches use synthetic manifests and an in-memory transport."""

from hashlib import sha256
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from domain.packs.format import PackError, build_pack, canonical
from domain.packs.index import ScopeSelection, fetch_snapshot

INDEX_URL = "https://publisher.example.invalid/index.json"
EU_URL = "https://publisher.example.invalid/eu.json"
NA_URL = "https://publisher.example.invalid/na.json"


def signed_index(key: Ed25519PrivateKey, packs: dict[str, bytes]) -> bytes:
    public = key.public_key().public_bytes_raw()
    content = {
        "format": "hireex-pack-index/0",
        "publisher": {"key_id": sha256(public).hexdigest()[:16], "public_key": public.hex()},
        "packs": [
            {
                "scope": {
                    "region": region,
                    "role_family": "engineering",
                    "language": "en",
                },
                "created": "2026-12-12",
                "url": url,
                "size": len(packs[url]),
                "sha256": sha256(packs[url]).hexdigest(),
            }
            for region, url in (("eu", EU_URL), ("na", NA_URL))
            if url in packs
        ],
    }
    return canonical({**content, "signature": key.sign(canonical(content)).hex()})


def pack(key: Ed25519PrivateKey, region: str, entries: list[dict[str, Any]] | None = None) -> bytes:
    document = build_pack(
        key,
        {"region": region, "role_family": "engineering", "language": "en"},
        entries
        if entries is not None
        else [{"kind": "source", "adapter": "greenhouse", "slug": f"synthetic-{region}"}],
    )
    document["created"] = "2026-12-12"
    document.pop("signature")
    return canonical({**document, "signature": key.sign(canonical(document)).hex()})


class Transport:
    def __init__(self, index: bytes, packs: dict[str, bytes]) -> None:
        self.responses = {INDEX_URL: index, **packs}
        self.requests: list[str] = []

    async def __call__(self, url: str, limit: int) -> bytes:
        self.requests.append(url)
        result = self.responses[url]
        assert len(result) <= limit
        return result


async def test_snapshot_downloads_only_selected_region() -> None:
    key = Ed25519PrivateKey.generate()
    packs = {EU_URL: pack(key, "eu"), NA_URL: pack(key, "na")}
    transport = Transport(signed_index(key, packs), packs)
    selection = ScopeSelection(regions=["EU"], role_families=["engineering"])
    result = await fetch_snapshot(INDEX_URL, selection, None, transport)
    assert result.publisher.public_key == key.public_key().public_bytes_raw().hex()
    assert [item.scope.region for item in result.packs] == ["eu"]
    assert transport.requests == [INDEX_URL, EU_URL]


async def test_changed_publisher_stops_before_pack_requests() -> None:
    new_key = Ed25519PrivateKey.generate()
    old_key = Ed25519PrivateKey.generate().public_key().public_bytes_raw().hex()
    packs = {EU_URL: pack(new_key, "eu")}
    transport = Transport(signed_index(new_key, packs), packs)
    selection = ScopeSelection(regions=["eu"], role_families=["engineering"])
    with pytest.raises(PackError, match="publisher key changed"):
        await fetch_snapshot(INDEX_URL, selection, old_key, transport)
    assert transport.requests == [INDEX_URL]


@pytest.mark.parametrize("change", ["hash", "signer", "scope"])
async def test_snapshot_rejects_invalid_pack(change: str) -> None:
    key = Ed25519PrivateKey.generate()
    signer = Ed25519PrivateKey.generate() if change == "signer" else key
    content = pack(signer, "na" if change == "scope" else "eu")
    packs = {EU_URL: content}
    index = signed_index(key, packs)
    if change == "hash":
        packs[EU_URL] = content[:-1] + b" "
    transport = Transport(index, packs)
    selection = ScopeSelection(regions=["eu"], role_families=["engineering"])
    with pytest.raises(PackError):
        await fetch_snapshot(INDEX_URL, selection, None, transport)
