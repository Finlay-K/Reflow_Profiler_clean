"""Build manual lookup links for parts without a confirmed datasheet."""
from __future__ import annotations
from urllib.parse import urlencode


def lookup_url(mpn: str, manufacturer: str = '') -> str:
    """Return an official AllDatasheet lookup URL for a supplied MPN.

    When a trustworthy manufacturer is known we can use the website's supported
    part/manufacturer link service; otherwise use its documented part search.
    Both may present search results rather than a verified datasheet.
    """
    part = str(mpn or '').strip()
    if not part or part.casefold() in {'na', 'n/a', 'unknown', 'tbd', '-'}:
        return ''
    make = str(manufacturer or '').strip()
    if make:
        return 'https://www.alldatasheet.com/link/datasheet.jsp?' + urlencode({'p': part, 'm': make})
    return 'https://www.alldatasheet.net/view.jsp?' + urlencode({'Searchword': part})


def add_lookup(result: dict, mpn: str) -> dict:
    """Return a copy with a safe fallback lookup, preserving supplier status.

    Supplier metadata can identify manufacturer only for exact MPN matches.
    Partial matches must not supply manufacturers for a fallback search.
    """
    enriched = dict(result)
    manufacturer = enriched.get('manufacturer', '') if enriched.get('status') == 'matched' else ''
    enriched['alldatasheet_url'] = lookup_url(mpn, manufacturer)
    enriched['alldatasheet_verified'] = False
    enriched['alldatasheet_note'] = 'Opens an external lookup; datasheet availability and MPN identity require review.'
    return enriched
