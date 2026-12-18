"""Review gate: only explicitly approved, sourced component values enter aggregation.

The preview is not an oven profile.  Automatically extracted PDF/OCR suggestions
are deliberately kept in a separate dictionary until an operator approves them.
"""
from __future__ import annotations
import math
from .specs import LIMITS, FIELDS

PAIR_FIELDS = {'soakTemp', 'soakTime', 'tal'}
ALLOYS = {'any', 'lead-free', 'leaded'}

def _numeric(value, field):
    if value is None or value == '':
        return None
    if isinstance(value, bool):
        raise ValueError(f'{field}: expected a number')
    try:
        val = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f'{field}: expected a number') from exc
    if not math.isfinite(val):
        raise ValueError(f'{field}: not a finite number')
    return val

def validate_reviews(rows, bom):
    """Replace approved records; validate identity, units, range bounds and source."""
    if not isinstance(rows, list) or len(rows) > 5000:
        raise ValueError('Expected a list of up to 5000 component review entries')
    available = {r.mpn.strip().upper() for r in bom if r.mpn.strip()}
    approved = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('Invalid component review record')
        mpn = str(row.get('mpn') or '').strip().upper()
        if mpn not in available:
            raise ValueError(f'Unknown BoM MPN: {mpn[:80]}')
        if mpn in approved:
            raise ValueError(f'Duplicate approved MPN: {mpn}')
        if row.get('approved') is not True:
            continue
        source = str(row.get('source') or '').strip()
        if len(source) > 2000:
            raise ValueError(f'{mpn}: source reference is too long')
        mode = str(row.get('alloy') or 'any').strip().lower()
        if mode not in ALLOYS:
            raise ValueError(f'{mpn}: select a valid solder-alloy applicability')
        incoming = row.get('spec') or {}
        if not isinstance(incoming, dict) or any(k not in FIELDS for k in incoming):
            raise ValueError(f'{mpn}: invalid thermal parameter names')
        spec = {}
        for key, raw in incoming.items():
            low_lim, high_lim = LIMITS[key]
            if key in PAIR_FIELDS:
                if not isinstance(raw, (list, tuple)) or len(raw) != 2:
                    raise ValueError(f'{mpn}: {key} requires minimum and maximum values')
                low = _numeric(raw[0], f'{mpn} {key} minimum')
                high = _numeric(raw[1], f'{mpn} {key} maximum')
                if low is None and high is None:
                    continue
                if low is None or high is None or not (low_lim <= low <= high <= high_lim):
                    raise ValueError(f'{mpn}: enter a valid min/max range for {key}')
                spec[key] = [low, high]
            else:
                value = _numeric(raw, f'{mpn} {key}')
                if value is None:
                    continue
                if not (low_lim < value <= high_lim):
                    raise ValueError(f'{mpn}: {key} must be >{low_lim} and <= {high_lim}')
                spec[key] = value
        if spec:
            if not source:
                raise ValueError(f'{mpn}: provide the manufacturer datasheet/page reference')
            approved[mpn] = {'spec': spec, 'source': source, 'alloy': mode, 'reviewed': True}
    return approved
