"""Cache helpers for public listings/search.

Rules:
- Cache ONLY public, non-personalized data.
- Never cache live availability or payment info.
- Versioned keys for invalidation: bump CACHE_VERSION to flush stale data.
"""
import hashlib
import json

from django.conf import settings
from django.core.cache import cache

CACHE_VERSION = getattr(settings, "CACHE_LISTINGS_VERSION", "v1")


def search_cache_key(query: str) -> str:
    q = (query or "").strip().lower()
    digest = hashlib.md5(q.encode()).hexdigest()[:12]
    return f"tripway:search:{CACHE_VERSION}:{digest}"


def listings_cache_key(kind: str, params: dict) -> str:
    blob = json.dumps(params or {}, sort_keys=True, default=str)
    digest = hashlib.md5(blob.encode()).hexdigest()[:12]
    return f"tripway:listings:{CACHE_VERSION}:{kind}:{digest}"


def get_search(query: str):
    return cache.get(search_cache_key(query))


def set_search(query: str, payload: dict):
    ttl = getattr(settings, "CACHE_SEARCH_TTL", 300)
    cache.set(search_cache_key(query), payload, timeout=ttl)


def invalidate_search():
    # Version bump approach for bulk invalidation (cheap + atomic enough).
    # Settings-driven; ops can bump CACHE_LISTINGS_VERSION env to flush.
    cache.delete_pattern("tripway:search:*") if hasattr(cache, "delete_pattern") else None


def get_listings(kind: str, params: dict):
    return cache.get(listings_cache_key(kind, params))


def set_listings(kind: str, params: dict, payload: dict):
    ttl = getattr(settings, "CACHE_LISTINGS_TTL", 600)
    cache.set(listings_cache_key(kind, params), payload, timeout=ttl)


def invalidate_listings(kind: str = "*"):
    if hasattr(cache, "delete_pattern"):
        try:
            cache.delete_pattern(f"tripway:listings:{CACHE_VERSION}:{kind}:*")
            cache.delete_pattern(f"tripway:search:{CACHE_VERSION}:*")
        except Exception:
            pass
    # Fallback: bump is handled by ops via CACHE_LISTINGS_VERSION.
