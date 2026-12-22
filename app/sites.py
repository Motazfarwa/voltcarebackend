"""Several websites (brands) share this backend and database.

Each public request carries the header `X-Site: <slug>` (set by the website's frontend).
The slug is stored on leads, orders, diagnostics, contact requests, chats and quotes,
so the shared back-office can tell which website a customer came through.
"""
from fastapi import Header

from app.config import get_settings


def normalize(slug: str | None) -> str:
    s = get_settings()
    slug = (slug or "").strip().lower()
    return slug if slug in s.sites else s.default_site


def current_site(x_site: str = Header("", alias="X-Site")) -> str:
    return normalize(x_site)


def site_name(slug: str | None) -> str:
    s = get_settings()
    return s.sites.get(normalize(slug), s.APP_NAME)
