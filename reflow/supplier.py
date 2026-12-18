"""Supplier Search API adapter, with conservative loose manufacturer-number matching.

Normalised exact matches may automatically yield a datasheet URL. Partial matches
are presented as *review candidates*, never silently accepted as the target MPN.
This module extracts no numerical reflow specifications.
"""
from __future__ import annotations
import json
import re
import threading
import time
from urllib import error, parse, request

API_ROOT = 'https://api.mouser.com/api/v1/search'

# The current Mouser Search API limit is 30 calls per minute.
# Pace every live HTTP request, including fallback searches.
_request_lock = threading.Lock()
_last_request_at = 0.0

def _pace_live_request():
    global _last_request_at
    with _request_lock:
        wait = 2.15 - (time.monotonic() - _last_request_at)
        if wait > 0:
            time.sleep(wait)
        _last_request_at = time.monotonic()


class SupplierError(Exception):
    pass


def normalise_part(value: str) -> str:
    return re.sub(r'[^a-z0-9]', '', str(value or '').casefold())


def candidate_numbers(mpn: str) -> list[str]:
    raw = mpn.strip()
    candidates = [raw] if raw else []
    norm = normalise_part(raw)
    if norm and norm != raw.casefold():
        candidates.append(norm)
    if norm.isdigit():
        for i in (4, 5, 6, len(norm)//2):
            if 1 <= i < len(norm):
                v = f'{norm[:i]}-{norm[i:]}'
                if v not in candidates:
                    candidates.append(v)
    return candidates[:5]


def _query(endpoint: str, payload: dict, key: str, opener, timeout: int) -> list[dict]:
    """Submit a Search API request and return safe, actionable diagnostics."""
    url = API_ROOT + '/' + endpoint + '?' + parse.urlencode({'apiKey': key.strip()})
    req = request.Request(url, data=json.dumps(payload).encode('utf-8'), headers={
        'Content-Type': 'application/json', 'Accept': 'application/json'}, method='POST')
    if opener is request.urlopen:
        _pace_live_request()
    try:
        with opener(req, timeout=timeout) as response:
            body = json.load(response)
    except error.HTTPError as exc:
        code = exc.code
        if code in (401, 403):
            message = 'Search API key rejected, inactive or not authorised'
        elif code == 429:
            message = 'Search API rate limit reached; try again later'
        elif code == 400:
            message = 'Search API rejected the request format'
        elif code >= 500:
            message = 'Supplier API currently unavailable'
        else:
            message = 'Search API request failed'
        raise SupplierError(f'HTTP {code}: {message}') from None
    except error.URLError as exc:
        reason = getattr(exc, 'reason', None)
        detail = type(reason).__name__ if reason is not None else 'connection error'
        raise SupplierError(f'Cannot connect to Supplier API ({detail}); check firewall, proxy and SSL certificates') from None
    except (TimeoutError, OSError) as exc:
        raise SupplierError(f'Supplier connection failed ({type(exc).__name__})') from None
    except (ValueError, TypeError):
        raise SupplierError('Supplier returned invalid JSON') from None
    if not isinstance(body, dict):
        raise SupplierError('Supplier returned an unexpected response')
    if body.get('Errors'):
        raise SupplierError('Supplier reported an API error; confirm key permissions and search request')
    results = body.get('SearchResults') or {}
    if not isinstance(results, dict):
        raise SupplierError('Supplier returned malformed search results')
    parts = results.get('Parts') or []
    if not isinstance(parts, list):
        raise SupplierError('Supplier returned malformed parts data')
    return [p for p in parts if isinstance(p, dict)]


def _rank(target: str, part: dict) -> int:
    original = normalise_part(target)
    mfr = normalise_part(part.get('ManufacturerPartNumber', ''))
    if original and original == mfr:
        return 100
    if len(original) >= 6 and len(mfr) >= 6 and (original in mfr or mfr in original):
        return 50
    return 0


def _datasheet(part: dict) -> str:
    for field in ('DataSheetUrl', 'DatasheetUrl', 'DataSheetURL', 'DataSheet'):
        url = part.get(field)
        if isinstance(url, str) and url.startswith('https://'):
            return url
    for p in part.get('ProductDocumentLinks') or []:
        if isinstance(p, dict):
            url = p.get('Url') or p.get('url')
            if isinstance(url, str) and url.startswith('https://') and '.pdf' in url.casefold():
                return url
    return ''


def search_part(mpn: str, api_key: str, *, opener=request.urlopen, timeout=15) -> dict:
    if not api_key.strip():
        raise SupplierError('Supplier API key is missing')
    target = mpn.strip()
    if not target:
        return {'status': 'no_mpn'}
    best = None
    best_score = -1
    seen = set()
    last_error = None
    for variant in candidate_numbers(target):
        try:
            parts = _query('partnumber', {'SearchByPartRequest': {
                'mouserPartNumber': variant, 'partSearchOptions': 'None'}}, api_key, opener, timeout)
        except SupplierError as exc:
            last_error = exc
            continue
        for part in parts:
            mfr = str(part.get('ManufacturerPartNumber') or '')
            if mfr in seen:
                continue
            seen.add(mfr)
            score = _rank(target, part)
            if score > best_score:
                best, best_score = part, score
        if best_score == 100:
            break
    if best_score < 100:
        try:
            parts = _query('keyword', {'SearchByKeywordRequest': {
                'keyword': target, 'records': 50, 'startingRecord': 0, 'searchOptions': 'None'}}, api_key, opener, timeout)
            for part in parts:
                score = _rank(target, part)
                if score > best_score:
                    best, best_score = part, score
        except SupplierError as exc:
            last_error = exc
    if best is None or best_score <= 0:
        if last_error and best_score <= 0:
            raise last_error
        return {'status':'not_found'}
    match = best_score == 100
    return {
        'status': 'matched' if match else 'candidate_review',
        'match_score': best_score,
        'manufacturer': str(best.get('Manufacturer') or ''),
        'manufacturer_mpn': str(best.get('ManufacturerPartNumber') or ''),
        'description': str(best.get('Description') or ''),
        'datasheet_url': _datasheet(best) if match else '',
        'note': ('Exact match ignoring case, punctuation and hyphens.' if match else
                 'Possible part-number variant only. Verify manufacturer and full MPN manually.'),
    }
