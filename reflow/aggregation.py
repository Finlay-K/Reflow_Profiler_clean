"""Build the reference and component profiles used by the chart and PDF report."""
from __future__ import annotations

import csv
import math
from functools import lru_cache
from pathlib import Path

from .pcb import PCBAttributes
from .constraints import summarise

PROFILE_DIR = Path(__file__).resolve().parent.parent / 'data' / 'profiles'
CURRENT_PROFILE_FILE = PROFILE_DIR / '1p6mm_latest_measured_reference.csv'
REFERENCE_THICKNESS_MM = 1.6
# Four layers is an assumption. The measured trace has no layer metadata.
REFERENCE_LAYERS = 4
REFERENCE_ALLOY = 'SAC305 (lead-free)'


def matches_reference(pcb: PCBAttributes) -> bool:
    return (math.isclose(pcb.thickness_mm, REFERENCE_THICKNESS_MM, abs_tol=1e-6)
            and pcb.layer_count == REFERENCE_LAYERS
            and pcb.solder_alloy == REFERENCE_ALLOY)


def aggregate(bom: list, sourced_specs: dict, pcb: PCBAttributes) -> dict:
    alloy = 'lead-free' if pcb.solder_alloy == REFERENCE_ALLOY else (
        'leaded' if pcb.solder_alloy == 'Sn63/Pb37' else 'unspecified')
    applicable = {mpn: rec for mpn, rec in sourced_specs.items()
                  if rec.get('alloy', 'any') in ('any', alloy)}
    summary = summarise(bom, applicable)
    summary['skipped_alloy_mpn_count'] = len(sourced_specs) - len(applicable)
    missing = [p['name'] for p in summary['constraints'] if p['status'] == 'missing']
    conflicts = [p['name'] for p in summary['constraints'] if p['status'] == 'conflict']
    summary['pcb'] = pcb.json()
    summary['envelope_status'] = 'conflict' if conflicts else ('partial' if missing else 'component_limits_available')
    summary['missing_parameters'] = missing
    summary['conflicting_parameters'] = conflicts
    summary['recommendation_ready'] = False
    summary['note'] = (
        'Reviewed component constraints are assessed separately from the user-defined baseline. '
        'Means describe distinct approved MPNs, while upper limits and overlapping ranges remain strict. No oven setpoints are generated. Non-reference board thickness/layer count requires a '
        'measured board profile or calibrated thermal model.')
    return summary


def _crossing_time(points: list[list[float]], level: float, rising: bool) -> float | None:
    for (t0, y0), (t1, y1) in zip(points, points[1:]):
        if rising and y0 < level <= y1 and y1 > y0:
            return t0 + (level-y0)/(y1-y0)*(t1-t0)
        if not rising and y0 >= level > y1 and y0 > y1:
            return t0 + (y0-level)/(y0-y1)*(t1-t0)
    return None


def _elapsed_over_threshold(points: list[list[float]], level: float) -> float | None:
    entry = _crossing_time(points, level, True)
    exit_ = _crossing_time(points, level, False)
    return None if entry is None or exit_ is None or exit_ <= entry else exit_ - entry


def _warp_time_span(points: list[list[float]], start: float, end: float,
                    target_duration: float) -> None:
    """Illustrative time warp, retaining the same sampled temperatures."""
    old = end-start
    if old <= 0 or target_duration <= 0:
        return
    diff = target_duration-old
    for p in points:
        t = p[0]
        if t > start:
            p[0] = t + diff*(min(t, end)-start)/old


def _adjust_peak(points: list[list[float]], maximum: float) -> bool:
    current = max(t for _, t in points)
    if current <= maximum:
        return False
    reduction = current-maximum
    for p in points:
        # Localised modulation of the melt/peak region; NOT an oven recipe.
        weight = max(0.0, min(1.0, (p[1]-175.0)/max(1.0,current-175.0)))
        p[1] -= reduction*weight
    return True


def _move_anchor_temperature(points: list[list[float]], anchor_s: float,
                             target_c: float, span_s: float) -> bool:
    """Local, illustrative anchor movement; NOT a calibrated heating model."""
    nearest = min(points, key=lambda p: abs(p[0] - anchor_s))
    shift = target_c - nearest[1]
    if abs(shift) < 0.05:
        return False
    for p in points:
        weight = max(0.0, 1.0 - abs(p[0] - anchor_s)/span_s)
        p[1] += shift * weight
    return True


def _adjust_soak_temperature(points: list[list[float]], low: float, high: float) -> bool:
    # A 150s measurement is a reproducible reference anchor, NOT a qualified soak boundary.
    anchor = next((p[1] for p in points if abs(p[0]-150)<0.01), None)
    if anchor is None or low <= anchor <= high:
        return False
    target = min(high, max(low, anchor))
    shift = target-anchor
    for p in points:
        # Fade into and out of illustrative soak window without moving peak.
        distance = abs(p[0]-150.0)
        weight = max(0, 1.0-distance/55.0)
        p[1] += shift*weight
    return True


def _limit_rates(points: list[list[float]], ramp: float | None,
                 cooling: float | None) -> bool:
    # Only add time when the original interval exceeds a reviewed upper-rate limit.
    changed = False
    extra = 0.0
    last_original_time = points[0][0]
    for i in range(1,len(points)):
        this_original_time = points[i][0]
        orig_dt = this_original_time-last_original_time
        dt_temp = points[i][1]-points[i-1][1]
        bound = ramp if dt_temp > 0 else cooling
        if bound is not None and bound > 0:
            additional = max(0.0, abs(dt_temp)/bound-orig_dt)
            if additional > 1e-7:
                changed = True
                extra += additional
        points[i][0] += extra
        last_original_time = this_original_time
    return changed


def _evaluated_metrics(points: list[list[float]], liquidus_c: float | None) -> dict:
    peak = max(t for _,t in points)
    ramp = max((b[1]-a[1])/(b[0]-a[0]) for a,b in zip(points,points[1:]))
    cooling = max((a[1]-b[1])/(b[0]-a[0]) for a,b in zip(points,points[1:]))
    tal = _elapsed_over_threshold(points, liquidus_c) if liquidus_c is not None else None
    # Near peak time is the interval between rising and falling crossings of (peak - 5°C).
    near_peak = _elapsed_over_threshold(points, peak-5)
    return {'peak_c':round(peak,2), 'ramp_c_per_s':round(ramp,3),
            'cooling_c_per_s':round(cooling,3),
            'tal_s':round(tal,2) if tal is not None else None,
            'near_peak_s':round(near_peak,2) if near_peak is not None else None,
            'duration_s':round(points[-1][0],2)}


# Default windows in seconds. Gaps represent transitions.
# Calculate TAL from the curve, independently of the displayed zones.
NOMINAL_ZONES = {
    'preheat': (0.0, 60.0),
    'soak': (80.0, 200.0),
    'tal': (215.0, 265.0),
    'cooling': (270.0, 380.0),
}


@lru_cache(maxsize=1)
def load_revised_default() -> tuple[tuple[float, float], ...]:
    """Read the 39 measured time and temperature pairs from the reference CSV."""
    with CURRENT_PROFILE_FILE.open('r', encoding='utf-8-sig', newline='') as file:
        reader = csv.DictReader(file)
        if reader.fieldnames != ['time_s', 'temperature_c']:
            raise ValueError('Uploaded 1.6 mm profile CSV has invalid headers')
        points = tuple((float(row['time_s']), float(row['temperature_c']))
                       for row in reader)
    if len(points) != 39 or points[0][0] != 0 or points[-1][0] != 380:
        raise ValueError('Uploaded 1.6 mm profile requires all 39 measurements')
    if any(not (math.isfinite(t) and math.isfinite(c)) for t, c in points):
        raise ValueError('Uploaded profile contains invalid measurements')
    if any(b[0] <= a[0] for a, b in zip(points, points[1:])):
        raise ValueError('Uploaded profile times must be strictly increasing')
    return points


def _map_time(source_time: float, old_anchors: list[float], new_anchors: list[float]) -> float:
    for i in range(1, len(old_anchors)):
        if source_time <= old_anchors[i]:
            fraction=(source_time-old_anchors[i-1])/(old_anchors[i]-old_anchors[i-1])
            return new_anchors[i-1]+fraction*(new_anchors[i]-new_anchors[i-1])
    return new_anchors[-1]


def _time_at_original(original: list[list[float]], shifted: list[list[float]], when: float) -> float:
    for i in range(1, len(original)):
        t0,t1 = original[i-1][0],original[i][0]
        if when <= t1:
            f=(when-t0)/(t1-t0)
            return shifted[i-1][0]+f*(shifted[i][0]-shifted[i-1][0])
    return shifted[-1][0]


def _zone_target(means: dict, values: dict, key: str, reference_duration: float) -> float:
    if key not in means:
        return reference_duration
    proposed = means[key]
    if isinstance(proposed,list):
        proposed = (proposed[0]+proposed[1])/2
    # The average is a target; conservative envelope checks remain separate.
    return max(10.0,min(600.0,float(proposed)))


def _shape_zone_temperatures(points: list[list[float]], means: dict, values: dict) -> bool:
    """Shift selected zone endpoints toward incorporated MPN means.

    Apply smooth *offsets to the measured trace*, rather than recreating the
    reference using fabricated straight-line/default temperatures. A soak-only
    edit must not alter the preheat trace at 0-60 s, and the 0 s value remains
    the spreadsheet's value. Edits do not touch the reference array itself.
    """
    preheat = means.get('preheatTemp')
    soak = means.get('soakTemp')
    if preheat is None and soak is None:
        return False

    original = {int(t): y for t, y in points}
    old_preheat = original[60]
    old_soak_start = original[80]
    old_soak_end = original[200]
    preheat_offset = (float(preheat) - old_preheat) if preheat is not None else 0.0
    soak_start_offset = (float(soak[0]) - old_soak_start) if soak is not None else 0.0
    soak_end_offset = (float(soak[1]) - old_soak_end) if soak is not None else 0.0

    changed = False
    for p in points:
        t = p[0]
        if t <= 60:
            delta = preheat_offset * (t / 60)
        elif t <= 80:
            f = (t - 60) / 20
            delta = preheat_offset * (1 - f) + soak_start_offset * f
        elif t <= 200:
            f = (t - 80) / 120
            delta = soak_start_offset * (1 - f) + soak_end_offset * f
        elif t < 215:
            delta = soak_end_offset * (215 - t) / 15
        else:
            delta = 0.0
        if abs(delta) > 1e-7:
            p[1] += delta
            changed = True
    return changed


def _move_peak_to_mean(points: list[list[float]],mean_peak: float) -> bool:
    """Move both higher and lower toward the arithmetic MPN mean.

    Plateau weighting prevents another point in the 220-260 s peak region
    overtaking the intended target when the requested peak is lower.
    This does NOT override stricter safety constraints; those are reported.
    """
    old_peak=max(t for _,t in points)
    delta=float(mean_peak)-old_peak
    if abs(delta)<0.0001:
        return False
    for p in points:
        t=p[0]
        if t<=200:
            w=0.0
        elif t<220:
            w=(t-200)/20
        elif t<=270:
            w=1.0
        else:
            # Keep the peak-driven cooling transition continuous, but
            # taper the adjustment to zero at the required 40 C endpoint.
            w=max(0.0, 1.0-(t-270)/110.0)**2
        p[1]+=delta*w
    return True


def preview_candidates(pcb: PCBAttributes, overview: dict | None) -> dict:
    """Generate the preview curves and report conflicts with reviewed limits."""
    reference=[[t,c] for t,c in load_revised_default()]
    candidate=[[t,c] for t,c in reference]
    rows=(overview or {}).get('constraints') or []
    values={p['key']:p['value'] for p in rows if p.get('status')=='available'}
    means={p['key']:p.get('mean') for p in rows if p.get('mean') is not None}
    conflicts=[p['name'] for p in rows if p.get('status')=='conflict']
    liquidus=217 if pcb.solder_alloy==REFERENCE_ALLOY else (183 if pcb.solder_alloy=='Sn63/Pb37' else None)
    adjustments=[]
    if _shape_zone_temperatures(candidate,means,values):
        adjustments.append('Preheat / soak temperature targets adjusted from MPN means')
    if 'peak' in means and _move_peak_to_mean(candidate,means['peak']):
        adjustments.append(f"Mean incorporated MPN peak target: {means['peak']:.1f} C")

    preheat_dur=_zone_target(means,values,'preheatTime',60.0)
    soak_dur=_zone_target(means,values,'soakTime',120.0)
    tal_dur=_zone_target(means,values,'tal',50.0)
    if 'preheatTime' in means and abs(preheat_dur-60)>0.01:
        adjustments.append('Preheat duration changed from 60 s')
    if 'soakTime' in means and abs(soak_dur-120)>0.01:
        adjustments.append('Soak duration changed from 120 s')
    if 'tal' in means and abs(tal_dur-50)>0.01:
        adjustments.append('Nominal TAL-zone duration changed from 50 s')

    # Keep the explicit 20-second transition, 15-second approach to TAL,
    # and 5-second step before cooling. Cooling may continue past 380 s if
    # a reviewed maximum cooling rate demands it.
    old=[0,60,80,200,215,265,270,380]
    new_preheat_end=preheat_dur
    new_soak_start=new_preheat_end+20
    new_soak_end=new_soak_start+soak_dur
    new_tal_start=new_soak_end+15
    new_tal_end=new_tal_start+tal_dur
    new_cool_start=new_tal_end+5
    new=[0,new_preheat_end,new_soak_start,new_soak_end,new_tal_start,
         new_tal_end,new_cool_start,new_cool_start+110]
    for p in candidate:
        p[0]=_map_time(p[0],old,new)

    if _limit_rates(candidate,values.get('ramp'),values.get('cooling')):
        adjustments.append('Durations extended to respect stricter ramp/cooling ceilings')

    if 'nearPeak' in values:
        peak=max(t for _,t in candidate)
        near=_elapsed_over_threshold(candidate,peak-5)
        if near is not None and near>values['nearPeak']:
            start=_crossing_time(candidate,peak-5,True)
            end=_crossing_time(candidate,peak-5,False)
            if start is not None and end is not None:
                _warp_time_span(candidate,start,end,max(1.0,values['nearPeak']))
                adjustments.append('Near-peak duration adjusted toward strictest limit')

    ref_metrics=_evaluated_metrics(reference,liquidus)
    candidate_metrics=_evaluated_metrics(candidate,liquidus)
    warnings=[]
    if not matches_reference(pcb):
        warnings.append('No calibrated baseline is stored for this board thickness, layer count or solder alloy. The reference curve is comparison only.')
    if conflicts:
        warnings.append('Conflicting component constraints: '+', '.join(conflicts))
    if 'peak' in means and 'peak' in values and means['peak']>values['peak']+.05:
        warnings.append(f"Mean peak {means['peak']:.1f} C exceeds strictest component maximum {values['peak']:.1f} C. Not approved for manufacture.")
    for key,measure in [('peak','peak_c'),('ramp','ramp_c_per_s'),
                        ('cooling','cooling_c_per_s'),('nearPeak','near_peak_s')]:
        if key in values and candidate_metrics.get(measure) is not None and candidate_metrics[measure]>values[key]+.05:
            warnings.append(f'Candidate exceeds reviewed {key} limit; manual/process review required.')
    if 'tal' in values and candidate_metrics['tal_s'] is not None:
        low,high=values['tal']
        if not low-.1<=candidate_metrics['tal_s']<=high+.1:
            warnings.append('Actual time above liquidus falls outside reviewed TAL limits.')
    if 'soakTemp' in values:
        low,high=values['soakTemp']
        # Evaluate the nominal SOAK points, not fixed row indices.
        if any(not low-.1<=temp<=high+.1 for time,temp in candidate
               if new_soak_start-.001<=time<=new_soak_end+.001):
            warnings.append('Mean soak temperatures fall outside at least one component limit.')
    if 'preheatTemp' in means and abs(means['preheatTemp']-reference[6][1])>.05:
        warnings.append('Preheat endpoint differs from measured reference; review the resulting heating rates.')
    if any(candidate[i][1]<candidate[i-1][1]-.01
           for i in range(1,len(candidate)) if candidate[i][0] <= new_tal_start):
        warnings.append('Candidate contains a temperature drop before TAL; review zone compatibility.')

    changed=any(abs(a[0]-b[0])>1e-5 or abs(a[1]-b[1])>1e-5 for a,b in zip(reference,candidate))
    zone_intervals={name:{'reference':[start,end],
                          'candidate':[_time_at_original(reference,candidate,start),
                                       _time_at_original(reference,candidate,end)]}
                    for name,(start,end) in NOMINAL_ZONES.items()}
    to_minutes=lambda arr:[[t/60,temp] for t,temp in arr]
    return {
        'board':to_minutes(reference),
        'component':to_minutes(candidate),
        'component_available':bool(values),
        'component_changed':changed,
        'board_reference_match':matches_reference(pcb),
        'reference_name':'Measured 1.6 mm reference',
        'reference_points':len(reference),
        'reference_layer_count_assumed':True,
        'zone_intervals':zone_intervals,
        'adjustments':adjustments,
        'warnings':warnings,
        'reference_metrics':ref_metrics,
        'candidate_metrics':candidate_metrics,
        'mean_peak_c':means.get('peak'),
        'strictest_peak_max_c':values.get('peak'),
        'liquidus_display_c':liquidus,
        'label':'MEASURED 1.6 MM REFERENCE / UNVALIDATED MEAN COMPONENT PREVIEW — NOT OVEN SETPOINTS',
    }
