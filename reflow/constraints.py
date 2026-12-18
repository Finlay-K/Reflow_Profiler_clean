"""Conservative aggregation; missing fields exert no numerical influence.

These are only data constraints, not generated oven settings. Incompatible
manufacturer ranges remain explicitly in conflict.
"""
from __future__ import annotations
from .specs import FIELDS

PARAMETERS = [
    {'key':'preheatTemp','name':'Ramp / preheat temperature','unit':'°C','type':'target','explain':'Mean documented preheat temperature (indicative)'},
    {'key':'preheatTime','name':'Preheat time','unit':'s','type':'target','explain':'Mean documented preheat time (indicative)'},
    {'key':'ramp','name':'Maximum ramp-up rate','unit':'°C/s','type':'max','explain':'Lowest documented upper limit'},
    {'key':'soakTemp','name':'Soak temperature window','unit':'°C','type':'intersection','explain':'Overlap of documented ranges'},
    {'key':'soakTime','name':'Soak duration','unit':'s','type':'intersection','explain':'Overlap of documented ranges'},
    {'key':'tal','name':'Time above liquidus (TAL)','unit':'s','type':'intersection','explain':'Overlap of documented ranges'},
    {'key':'peak','name':'Maximum peak temperature','unit':'°C','type':'max','explain':'Lowest documented upper limit'},
    {'key':'cooling','name':'Maximum cooling rate','unit':'°C/s','type':'max','explain':'Lowest documented upper limit'},
    {'key':'nearPeak','name':'Time within 5°C of peak','unit':'s','type':'max','explain':'Lowest documented upper limit'},
]


def summarise(bom: list, verified: dict) -> dict:
    # Count each distinct manufacturer part once. Multiple placements of a single
    # MPN must not bias the means (or relax a manufacturer safety limit).
    distinct = {r.mpn.strip().upper() for r in bom if r.mpn.strip()}
    specs = [verified.get(mpn, {}).get('spec') for mpn in sorted(distinct)]
    usable = sum(bool(spec) for spec in specs)
    filled = sum(sum(k in spec for k in FIELDS) for spec in specs if spec)
    constraints = []
    for p in PARAMETERS:
        values = [s[p['key']] for s in specs if s and p['key'] in s]
        if not values:
            bound, kind, mean = None, 'missing', None
        elif p['type'] == 'max':
            mean = sum(values) / len(values)
            bound, kind = min(values), 'available'
        elif p['type'] == 'target':
            mean = sum(values) / len(values)
            bound, kind = mean, 'available'
        else:
            mean = [sum(v[j] for v in values) / len(values) for j in (0,1)]
            low = max(v[0] for v in values)
            high = min(v[1] for v in values)
            bound, kind = ([low, high], 'available') if low <= high else (None, 'conflict')
        constraints.append({**p, 'value':bound, 'mean':mean,
                            'status':kind, 'contributors':len(values)})
    return {
        'lines': len(bom),
        'usable': usable,
        'excluded': len(distinct) - usable,
        'coverage': round(100*filled/(len(distinct)*len(FIELDS))) if distinct else 0,
        'constraints': constraints,
    }
