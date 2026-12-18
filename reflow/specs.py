"""Read sourced component limits from a CSV or TSV file."""
from __future__ import annotations
from .bom import parse_table

FIELDS = ('preheatTemp', 'preheatTime', 'ramp', 'soakTemp', 'soakTime', 'tal', 'peak', 'cooling', 'nearPeak')
HEADERS = {
    'preheatTemp': 'Ramp/preheat temperature (C)',
    'preheatTime': 'Preheat time (s)',
    'ramp': 'Max ramp (C/s)',
    'peak': 'Max peak (C)',
    'cooling': 'Max cooling (C/s)',
    'nearPeak': 'Max time near peak (s)',
}
RANGES = {
    'soakTemp': ('Soak temp min (C)', 'Soak temp max (C)'),
    'soakTime': ('Soak time min (s)', 'Soak time max (s)'),
    'tal': ('TAL min (s)', 'TAL max (s)'),
}
LIMITS = {
    'preheatTemp': (0, 350), 'preheatTime': (0, 3600),
    'ramp': (0, 20), 'soakTemp': (0, 350), 'soakTime': (0, 3600),
    'tal': (0, 3600), 'peak': (0, 350), 'cooling': (0, 20),
    'nearPeak': (0, 600),
}


def _number(raw: str, field: str) -> float | None:
    if not raw.strip():
        return None
    try:
        number = float(raw)
    except ValueError as exc:
        raise ValueError(f'Invalid numerical value for {field}: {raw!r}') from exc
    import math
    if not math.isfinite(number):
        raise ValueError(f'Non-finite value in {field}')
    return number


def parse_specs(data: bytes | str) -> dict[str, dict]:
    table = parse_table(data)
    if len(table) < 2:
        raise ValueError('Specification file requires a header and at least one part')
    headers = [c.strip().casefold() for c in table[0]]
    positions = {h: i for i, h in enumerate(headers)}
    if 'mpn' not in positions or 'source reference' not in positions:
        raise ValueError('The MPN and Source reference columns are required')
    out: dict[str, dict] = {}
    for line, row in enumerate(table[1:], start=2):
        def val(header: str) -> str:
            i = positions.get(header.casefold(), -1)
            return row[i].strip() if 0 <= i < len(row) else ''
        mpn = val('MPN').upper()
        source = val('Source reference')
        alloy = (val('Alloy') or val('Applicable solder') or 'any').lower()
        if alloy not in ('any', 'leaded', 'lead-free'):
            raise ValueError(f'Line {line}: invalid Alloy value')
        if not mpn:
            raise ValueError(f'Line {line}: missing MPN')
        if mpn in out:
            raise ValueError(f'Line {line}: duplicate MPN {mpn}')
        spec: dict = {}
        for field, header in HEADERS.items():
            v = _number(val(header), header)
            if v is not None:
                lo, hi = LIMITS[field]
                if not lo < v <= hi:
                    raise ValueError(f'Line {line}: {header} is outside accepted input range')
                spec[field] = v
        for field, (min_h, max_h) in RANGES.items():
            mn = _number(val(min_h), min_h)
            mx = _number(val(max_h), max_h)
            if (mn is None) != (mx is None):
                raise ValueError(f'Line {line}: both bounds are required for {field}')
            if mn is not None:
                lo, hi = LIMITS[field]
                if not (lo <= mn <= mx <= hi):
                    raise ValueError(f'Line {line}: invalid range for {field}')
                spec[field] = [mn, mx]
        if spec and not source:
            raise ValueError(f'Line {line}: reflow values need a Source reference')
        if spec:
            out[mpn] = {'spec': spec, 'source': source, 'alloy': alloy}
    if not out:
        raise ValueError('No complete, sourced reflow parameters found')
    return out
