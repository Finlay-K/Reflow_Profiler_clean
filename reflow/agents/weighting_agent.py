"""Rank profile weightings by constraint violations and weighted deviation."""
from __future__ import annotations
from math import sqrt
from .importance import IMPORTANCE, SCALES

# Prioritisation affects the score only.
# Manufacturer limits are checked separately.
FOCUS_MULTIPLIER = 3.0
from ..aggregation import NOMINAL_ZONES, _evaluated_metrics


def _blend(preview, fraction):
    return [[(1-fraction)*60*b[0]+fraction*60*c[0], (1-fraction)*b[1]+fraction*c[1]]
            for b,c in zip(preview['board'], preview['component'])]


def _sample(points, when):
    if when <= points[0][0]:
        return points[0][1]
    for a,b in zip(points, points[1:]):
        if when <= b[0]:
            f=(when-a[0])/max(1e-8,(b[0]-a[0]))
            return a[1]+f*(b[1]-a[1])
    return points[-1][1]


def _soak_boundaries(preview, weight):
    zones=preview.get('zone_intervals',{}).get('soak',{})
    ref=zones.get('reference',[80,200]); comp=zones.get('candidate',ref)
    return [ref[i]*(1-weight)+comp[i]*weight for i in (0,1)]


def _deviations(preview, overview, pcb, fraction, focus=None):
    """Normalised deviations at selected weight; maxima never drive upward."""
    bounds={p['key']:p for p in (overview or {}).get('constraints',[])}
    params={k:p for k,p in bounds.items() if p.get('status')=='available'}
    points=_blend(preview,fraction)
    metrics=_evaluated_metrics(points,preview.get('liquidus_display_c'))
    start,end=_soak_boundaries(preview,fraction)
    refpoints=_blend(preview,0)
    refstart,refend=_soak_boundaries(preview,0)
    details={}

    def score(key, normalised):
        return round(normalised * IMPORTANCE[key] / 10 *
                     (FOCUS_MULTIPLIER if focus == key else 1.0), 4)

    def record(key,reference,current,target,scale,reason,limit=False):
        if reference is None or current is None or target is None:return
        raw=max(0.,current-target) if limit else abs(current-target)
        refraw=max(0.,reference-target) if limit else abs(reference-target)
        details[key]={'key':key,'importance':IMPORTANCE[key], 'reference':round(reference,3),
                      'selected':round(current,3),'target':round(target,3),
                      'scale':scale,'initial_deviation':round(refraw/scale,4),
                      'residual_deviation':round(raw/scale,4),
                      'priority_score':score(key,refraw/scale),
                      'residual_score':score(key,raw/scale),
                      'explanation':reason,'limit':limit}

    if 'soakTime' in params:
        mid=sum(params['soakTime']['mean'])/2
        record('soak_duration',refend-refstart,end-start,mid,SCALES['soak_duration'],
               'Soak duration versus the midpoint of incorporated MPN ranges')
    if 'soakTemp' in params:
        desired=params['soakTemp']['mean']
        base=[_sample(refpoints,refstart),_sample(refpoints,refend)]
        value=[_sample(points,start),_sample(points,end)]
        scale=SCALES['soak_temperature']
        # comparable RMS of the two zone boundary temperature discrepancies
        referr=sqrt(sum((a-b)**2 for a,b in zip(base,desired))/2)
        selerr=sqrt(sum((a-b)**2 for a,b in zip(value,desired))/2)
        details['soak_temperature']={'key':'soak_temperature','importance':IMPORTANCE['soak_temperature'],
            'reference':round(sum(base)/2,3),'selected':round(sum(value)/2,3),
            'target':round(sum(desired)/2,3),'scale':scale,
            'initial_deviation':round(referr/scale,4),'residual_deviation':round(selerr/scale,4),
            'priority_score':score('soak_temperature',referr/scale),'residual_score':score('soak_temperature',selerr/scale),
            'explanation':'Soak-zone endpoint temperatures versus MPN range means', 'limit':False}
    if 'preheatTemp' in params:
        reference=_sample(refpoints,60); current=_sample(points,60)
        record('preheat_temperature',reference,current,params['preheatTemp']['mean'],
               SCALES['preheat_temperature'],'Preheat endpoint versus MPN mean')
    if 'peak' in params:
        # Score only the excess above a package limit.
        maximum=params['peak']['value']
        record('peak_temperature',max(p[1] for p in refpoints),metrics['peak_c'],maximum,
               SCALES['peak_temperature'],'Peak must not exceed most restrictive approved maximum',True)
    if 'nearPeak' in params:
        base=_evaluated_metrics(refpoints,preview.get('liquidus_display_c'))['near_peak_s']
        record('near_peak',base,metrics['near_peak_s'],params['nearPeak']['value'],
               SCALES['near_peak'],'Near-peak exposure must not exceed limit',True)
    if 'tal' in params:
        low,high=params['tal']['value']; ref=_evaluated_metrics(refpoints,preview.get('liquidus_display_c'))['tal_s']; actual=metrics['tal_s']
        # zero deviation if within the permitted interval
        def gap(v):return None if v is None else (low-v if v<low else v-high if v>high else 0.0)
        if ref is not None and actual is not None:
            refgap,actgap=gap(ref),gap(actual); scale=SCALES['tal']
            details['tal']={'key':'tal','importance':8,'reference':round(ref,3),'selected':round(actual,3),
              'target':f'{low:g}–{high:g}', 'scale':scale,
              'initial_deviation':round(refgap/scale,4),'residual_deviation':round(actgap/scale,4),
              'priority_score':score('tal',refgap/scale),'residual_score':score('tal',actgap/scale),
              'explanation':'Actual time above liquidus versus approved range','limit':False}
    # Board properties provide context until a thermal model is calibrated.
    for key,actual,ref in [('pcb_thickness',pcb.thickness_mm,1.6),('pcb_layers',pcb.layer_count,4)]:
        if actual != ref:
            scale=SCALES[key]; dev=abs(actual-ref)/scale
            details[key]={'key':key,'importance':IMPORTANCE[key], 'reference':ref,'selected':actual,
                'target':ref,'scale':scale,'initial_deviation':round(dev,4),
                'residual_deviation':round(dev,4),'priority_score':0.,'residual_score':0.,
                'explanation':'Uncalibrated PCB construction change; requires measured baseline',
                'limit':False,'context_only':True}
    # Rate ceilings: mandatory rather than the preferred slope. No upward
    # incentive from a loose maximum. Ranking reports only violated limits.
    hard=[]
    for field,metric,key in [('peak','peak_c','peak_temperature'),
                             ('ramp','ramp_c_per_s','ramp_cooling'),
                             ('cooling','cooling_c_per_s','ramp_cooling'),
                             ('nearPeak','near_peak_s','near_peak')]:
        if field in params and metrics[metric] is not None:
            excess=max(0,metrics[metric]-params[field]['value'])
            if excess>0.05:hard.append({'parameter':field,'excess':round(excess,3),
                                    'limit':params[field]['value'],'measured':metrics[metric]})
    if 'tal' in params and metrics['tal_s'] is not None:
        lo,hi=params['tal']['value']
        if not lo-.05<=metrics['tal_s']<=hi+.05:
            hard.append({'parameter':'tal','measured':metrics['tal_s'],'limit':[lo,hi]})
    if 'soakTemp' in params:
        lo,hi=params['soakTemp']['value']
        for time in (start,end):
            v=_sample(points,time)
            if not lo-.05<=v<=hi+.05:
                hard.append({'parameter':'soakTemp','measured':round(v,2),'limit':[lo,hi]});break
    return details,hard


def recommend(pcb,overview,preview,bom=None,verified=None,focus=None):
    """Choose the least-penalised candidate, record explainable top-3 reasons.

    Reference preservation is a soft objective; verified manufacturer limits
    are hard feasibility checks (no average can relax them).
    """
    if focus not in (None, *IMPORTANCE):
        raise ValueError('Unknown agent priority parameter')
    template={'focus_parameter':focus,'focus_multiplier':FOCUS_MULTIPLIER if focus else 1.0,
        'focus_applied':False,'available':False,'board_weight':100,'component_weight':0,
        'mode':'reference_only','ranks':[],'candidates_evaluated':0,
        'warnings':[],'scales':SCALES,'priorities':IMPORTANCE,
        'algorithm':'Normalised residual error + reference regularisation; provisional scales'}
    if not (overview and preview.get('component_available')):return {**template,'reason':'No incorporated component parameters; use measured reference.'}
    # Keep the evidence-based baseline ranking independent of an operator's
    # subsequent preference. Focus affects candidate optimisation only.
    base_details, _ = _deviations(preview,overview,pcb,0,focus=None)
    automatic = recommend(pcb,overview,preview,bom,verified,focus=None) if focus else None
    if focus:
        selected=base_details.get(focus)
        if not selected or selected.get('context_only') or selected['initial_deviation'] <= 0:
            # Ignore a priority without an applicable deviation.
            default=automatic
            default.update({'focus_parameter':focus,'focus_multiplier':FOCUS_MULTIPLIER,
                            'focus_applied':False,
                            'automatic_board_weight':automatic['board_weight'],
                            'automatic_component_weight':automatic['component_weight']})
            default['reason']=(f'Selected priority {focus.replace("_", " ")} has no actionable '
                               'deviation from the reference. Using the unbiased agent recommendation. ' + default['reason'])
            default.setdefault('warnings',[]).append(
                'A chosen priority can affect weighting only when reviewed, applicable data create a measurable deviation.')
            return default
    template['focus_applied']=bool(focus)
    ranked=sorted((d for d in base_details.values() if not d.get('context_only') and d['priority_score']>0),
                  key=lambda d:-d['priority_score'])
    if not ranked:
        return {**template,'reason':'Reference meets available limits; no supported deviation demands component weighting.',
                'ranks':[], 'warnings':['No adjustment warranted by applicable numerical constraints.']}
    outcome=[]
    for pct in range(0,101,5):
        weight=pct/100
        deviations,hard=_deviations(preview,overview,pcb,weight,focus)
        residual=sum(v['residual_score']**2 for v in deviations.values() if not v.get('context_only'))
        # Penalise departures from the measured reference.
        regulariser=.22*(weight**2)
        outcome.append((len(hard), residual+regulariser, pct, deviations,hard))
    # Rank by violation count, penalised error and component percentage.
    winner=min(outcome,key=lambda x:(x[0],round(x[1],8),x[2]))
    pct=winner[2]; chosen=winner[3]
    # Report residuals using the baseline priorities.
    chosen_unbiased, _ = _deviations(preview,overview,pcb,pct,focus=None)
    # Keep the three highest initial priority scores.
    rankrows=[]
    for entry in ranked[:3]:
        row=dict(entry)
        selected=chosen_unbiased.get(entry['key'],entry)
        row['remaining_deviation']=selected['residual_deviation']
        row['improvement']=round(max(0,entry['priority_score']-selected['residual_score']),4)
        rankrows.append(row)
    caution=[]
    if winner[4]:caution.append('No tested weighting satisfies every reviewed limit; operator review required.')
    if pcb.thickness_mm!=1.6 or pcb.layer_count!=4:
        caution.append('PCB differs from reference; agent cannot infer board thermal response without calibration.')
    # Identify the most divergent reviewed MPN for each ranked reason. These
    # names/refs are explanatory, never used to relax the numerical limits.
    fields={'soak_duration':'soakTime','soak_temperature':'soakTemp',
            'peak_temperature':'peak','near_peak':'nearPeak','tal':'tal',
            'preheat_temperature':'preheatTemp'}
    if bom and verified:
        for row in rankrows:
            field=fields.get(row['key'])
            if not field:continue
            candidates=[]
            for mpn,rec in verified.items():
                spec=rec.get('spec',{})
                if field not in spec:continue
                value=spec[field]
                if isinstance(value,(list,tuple)):
                    value=sum(value)/len(value)
                if not isinstance(value,(int,float)):continue
                # Representative distance from the measured reference. For
                # documented maxima, count only a more restrictive ceiling.
                distance=max(0,row['reference']-value) if field in ('peak','nearPeak') else abs(row['reference']-value)
                candidates.append((distance,mpn))
            if candidates:
                _,mpn=max(candidates)
                row['leading_mpn']=mpn
                row['references']=[r.ref for r in bom if r.mpn.strip().upper()==mpn and r.ref]
    return {**template,'available':True,'board_weight':100-pct,'component_weight':pct,
            'automatic_board_weight':automatic['board_weight'] if automatic else 100-pct,
            'automatic_component_weight':automatic['component_weight'] if automatic else pct,
            'mode':'agent_recommended','ranks':rankrows,'candidates_evaluated':len(outcome),
            'warnings':caution,'unresolved_constraints':winner[4],
            'objective':round(winner[1],5),'reason':(f'Analysed {len(outcome)} candidate weightings using incorporated MPN evidence.'
                + (f' Operator preference: {focus.replace("_", " ")} (×{FOCUS_MULTIPLIER:g} in candidate selection only). The original top-three factors remain unchanged.' if focus else '')),
            'selected_score':round(sum(v['residual_score'] for v in chosen.values() if not v.get('context_only')),4)}
