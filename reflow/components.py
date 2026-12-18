"""BoM import, supplier lookup and datasheet extraction."""
from __future__ import annotations
from .bom import BomRow, parse_bom
from .specs import parse_specs
from .supplier import search_part, SupplierError
from .alldatasheet import add_lookup
from .datasheets import inspect_datasheet, pdf_support

MAX_SEARCH_PARTS = 50


def upload_bom(data: bytes | str) -> list[BomRow]:
    return parse_bom(data)


def upload_specifications(data: bytes | str, bom: list[BomRow]) -> dict:
    records = parse_specs(data)
    referenced_mpns = {r.mpn.strip().upper() for r in bom if r.mpn.strip()}
    return {mpn: record for mpn, record in records.items() if mpn in referenced_mpns}


def lookup_components(bom: list[BomRow], api_key: str = '', *,
                      search=search_part, on_progress=None) -> dict:
    """Supplier lookup with AllDatasheet navigation fallback.

    The fallback is an unverified, browser-facing search link, never scraped or
    counted as a verified datasheet. Neither source contributes unreviewed limits.
    """
    mpns = list(dict.fromkeys(r.mpn.strip().upper() for r in bom if r.mpn.strip()
                               and r.mpn.strip().casefold() not in ('na','n/a','tbd','unknown','-')))
    if not api_key.strip():
        results = {mpn: add_lookup({'status': 'unconfigured'}, mpn) for mpn in mpns}
        for mpn in mpns:
            if on_progress is not None:
                on_progress(mpn)
        return results
    results = {}
    # Request-level throttling (including fallbacks) lives in supplier.py.
    for mpn in mpns[:MAX_SEARCH_PARTS]:
        try:
            results[mpn] = add_lookup(search(mpn, api_key), mpn)
        except SupplierError as exc:
            results[mpn] = add_lookup({'status': 'error', 'message': str(exc)}, mpn)
        finally:
            if on_progress is not None:
                on_progress(mpn)
    for mpn in mpns[MAX_SEARCH_PARTS:]:
        results[mpn] = add_lookup({'status':'skipped', 'message':'50 unique MPN search limit'}, mpn)
        if on_progress is not None:
            on_progress(mpn)
    return results


def extract_component_reflow(results: dict, *, inspect=inspect_datasheet, on_progress=None) -> dict:
    """Retrieve PDFs for strong matches; return unreviewed suggestions, not constraints."""
    out = {}
    for mpn, info in results.items():
        url = info.get('datasheet_url', '')
        if info.get('status') == 'matched' and url:
            out[mpn] = inspect(mpn, url)
        else:
            out[mpn] = {'mpn': mpn, 'status': 'no_verified_datasheet', 'reflow': {},
                        'source_url': '', 'snippet':'', 'warning':'No accepted datasheet to inspect'}
        if on_progress is not None:
            on_progress(mpn)
    return out
