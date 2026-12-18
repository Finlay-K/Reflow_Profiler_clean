"""Export the selected profile as an A4 PDF for engineering review."""
from __future__ import annotations

from datetime import datetime
from io import BytesIO
from math import ceil, isfinite

from .aggregation import _evaluated_metrics

COLORS = {
    'burg': '#57001a', 'primary': '#871235', 'accent': '#d61e55',
    'blush': '#e6d3d9', 'text': '#161016', 'muted': '#665960',
    'line': '#e7dce0', 'soft': '#f8f4f5', 'white': '#ffffff',
}
ZONE_LABELS = [('preheat', 'Preheat'), ('soak', 'Soak'), ('tal', 'TAL zone'), ('cooling', 'Cooling')]


def selected_profile(preview: dict, pcb_weight: float) -> dict:
    """Reproduce the chart's JS weighting, including its time-axis blending."""
    if isinstance(pcb_weight, bool) or not isinstance(pcb_weight, (float, int)):
        raise ValueError('PCB weighting must be numeric')
    weight = float(pcb_weight)
    if not isfinite(weight) or not 0 <= weight <= 100:
        raise ValueError('PCB weighting must be between 0 and 100')
    board, component = preview.get('board'), preview.get('component')
    if not isinstance(board, list) or not isinstance(component, list) or len(board) != len(component) or len(board) < 2:
        raise ValueError('Cannot export an incomplete profile')
    effective = (1 - weight / 100) if preview.get('component_available') else 0.0
    selected = [[round(60 * (b[0]*(1-effective) + p[0]*effective), 9),
                 b[1]*(1-effective) + p[1]*effective]
                for b, p in zip(board, component)]
    reference = [[round(60*t, 9), v] for t, v in board]
    zones = {}
    for name, value in (preview.get('zone_intervals') or {}).items():
        old, new = value['reference'], value['candidate']
        zones[name] = [old[j] * (1-effective) + new[j] * effective for j in (0, 1)]
    for (t0,_), (t1,_) in zip(selected, selected[1:]):
        if t1 <= t0:
            raise ValueError('Selected profile contains invalid timing')
    return {'selected': selected, 'reference': reference, 'zones': zones,
            'metrics': _evaluated_metrics(selected, preview.get('liquidus_display_c')),
            'effective_component_weight': effective,
            'board_weight': weight,
            'liquidus': preview.get('liquidus_display_c')}


def temperature_at(points: list, sec: float) -> float:
    if sec <= points[0][0]:
        return points[0][1]
    for (x1, y1), (x2, y2) in zip(points, points[1:]):
        if sec <= x2:
            return y1 + (y2-y1) * (sec-x1)/(x2-x1)
    return points[-1][1]


def governing_components(bom: list, verified: dict, alloy: str) -> list[dict]:
    """Select up to five *distinct* MPN outliers from incorporated components.

    For each available numeric parameter, compare distinct compatible MPNs
    against their arithmetic mean. Range specifications use their midpoints.
    Absolute differences are normalised by the same provisional engineering
    scales used by the Weighting Agent, then priority-adjusted so degrees C,
    seconds and rates can be compared fairly. Each MPN can occupy only one
    row: its most distinctive parameter is shown.

    This is a descriptive comparison, not a recommendation to approach a
    manufacturer's maximum. A field with fewer than two MPNs cannot produce
    a meaningful outlier. No fictional MPNs or zero-deviation entries appear.
    """
    from .agents.importance import IMPORTANCE, SCALES

    active_alloy = 'lead-free' if alloy == 'SAC305 (lead-free)' else (
        'leaded' if alloy == 'Sn63/Pb37' else 'unspecified')
    refs: dict[str, list[str]] = {}
    for row in bom:
        mpn = str(row.mpn or '').strip().upper()
        if not mpn:
            continue
        refs.setdefault(mpn, [])
        for reference in str(row.ref or '').split(','):
            ref = reference.strip()
            if ref and ref not in refs[mpn]:
                refs[mpn].append(ref)

    # Prefix and units are descriptive. A component's 'peak' is a *maximum*
    # and not a target the reflow process should try to reach.
    measures = (
        ('Soak temperature', 'soakTemp', 'C', 'soak_temperature', None),
        ('Soak duration', 'soakTime', 's', 'soak_duration', None),
        ('Peak limit', 'peak', 'C', 'peak_temperature', None),
        ('Near-peak limit', 'nearPeak', 's', 'near_peak', None),
        ('TAL duration', 'tal', 's', 'tal', None),
        ('Preheat temperature', 'preheatTemp', 'C', 'preheat_temperature', None),
        ('Preheat duration', 'preheatTime', 's', None, 30.0),
        ('Ramp limit', 'ramp', 'C/s', 'ramp_cooling', None),
        ('Cooling limit', 'cooling', 'C/s', 'ramp_cooling', None),
    )
    eligible = {}
    for raw_mpn, record in verified.items():
        mpn = str(raw_mpn or '').strip().upper()
        if mpn not in refs or not isinstance(record, dict):
            continue
        if record.get('alloy', 'any') not in ('any', active_alloy):
            continue
        spec = record.get('spec')
        if isinstance(spec, dict):
            eligible[mpn] = spec

    outliers = []
    for label, field, unit, scale_key, fixed_scale in measures:
        values = []
        for mpn, spec in eligible.items():
            val = spec.get(field)
            if isinstance(val, (list, tuple)) and len(val) == 2:
                if (any(isinstance(v, bool) or not isinstance(v, (float, int)) or not isfinite(v) for v in val)
                        or val[0] > val[1]):
                    continue
                representative = (float(val[0]) + float(val[1])) / 2
            elif isinstance(val, (float, int)) and not isinstance(val, bool) and isfinite(val):
                representative = float(val)
            else:
                continue
            values.append((mpn, representative))
        if len(values) < 2:
            continue
        mean = sum(v for _, v in values) / len(values)
        scale = fixed_scale if fixed_scale is not None else SCALES[scale_key]
        importance = 7 if scale_key is None else IMPORTANCE[scale_key]
        for mpn, val in values:
            delta = val - mean
            if abs(delta) < 1e-8:
                continue
            normalised = abs(delta) / scale
            score = normalised * importance / 10
            # Signed delta makes lower-than-average values equally visible.
            fm = lambda x: f'{x:.1f}'.rstrip('0').rstrip('.')
            diff = f'{delta:+.1f}'.rstrip('0').rstrip('.')
            outliers.append({
                'measure': label, 'mpn': mpn, 'refs': ', '.join(refs[mpn]),
                'value': f'{fm(val)} / {fm(mean)} / {diff} {unit}',
                'mpn_value': val, 'mean': mean, 'deviation': delta,
                'normalised_deviation': normalised, 'score': score,
                'count': len(values), 'field': field,
            })

    # Keep each MPN's strongest difference. Score is used to compare
    # different units, never to relax engineering limits.
    outliers.sort(key=lambda row: (-row['score'], -row['normalised_deviation'],
                                   row['mpn'], row['measure']))
    selected = []
    used_mpns = set()
    for row in outliers:
        if row['mpn'] in used_mpns:
            continue
        selected.append(row)
        used_mpns.add(row['mpn'])
        if len(selected) == 5:
            break
    return selected


def _label(value, fallback='Not supplied'):
    if value is None or value == '':
        return fallback
    return str(value)


def build_profile_pdf(pcb: dict, bom: list, verified: dict,
                      preview: dict, pcb_weight: float) -> bytes:
    """Create an exact one-page, portrait A4 vector PDF, or raise a clear error."""
    from .simple_pdf import Canvas, A4, HexColor, stringWidth

    data = selected_profile(preview, pcb_weight)
    profile = data['selected']
    metrics = data['metrics']
    zones = data['zones']
    contributors = governing_components(bom, verified, pcb.get('solder_alloy', ''))
    W, H = A4
    M, R, INNER = 36, W-36, W-72
    output = BytesIO()
    c = Canvas(output, pagesize=A4, pageCompression=1)
    c.setTitle('Reflow Profiler - Reflow Profile Breakdown')
    c.setAuthor('Reflow Profiler (local export)')
    C = lambda key: HexColor(COLORS.get(key, key))

    def ellipsis(value, width, size=8.5, font='Helvetica'):
        value = str(value).replace('\n', ' ').replace('\r', ' ')
        if stringWidth(value, font, size) <= width:
            return value
        while value and stringWidth(value+'...', font, size) > width:
            value = value[:-1]
        return value+'...'

    def txt(x,y,s,size=9,color='text',font='Helvetica',maxwidth=None):
        c.setFillColor(C(color)); c.setFont(font,size)
        c.drawString(x,y,ellipsis(s,maxwidth,size,font) if maxwidth else str(s))

    def rt(x,y,s,size=9,color='text',font='Helvetica',maxwidth=None):
        c.setFillColor(C(color)); c.setFont(font,size)
        c.drawRightString(x,y,ellipsis(s,maxwidth,size,font) if maxwidth else str(s))

    def line(x1,y1,x2,y2,color='line',lw=.7):
        c.setStrokeColor(C(color));c.setLineWidth(lw);c.line(x1,y1,x2,y2)

    def rect(x,y,w,h,fill='soft',stroke=None,r=4):
        c.setFillColor(C(fill))
        c.setStrokeColor(C(stroke or fill))
        c.roundRect(x,y,w,h,r,stroke=bool(stroke),fill=1)

    def section(y,title,side=None):
        txt(M,y,title,10.5,'burg','Helvetica-Bold')
        if side:rt(R,y,side,7.2,'muted',maxwidth=340)

    c.setFillColor(C('primary'));c.rect(0,H-11,W,11,stroke=0,fill=1)
    txt(M,808,'REFLOW PROFILER',8.6,'primary','Helvetica-Bold')
    txt(M,780,'Reflow profile breakdown',21,'burg','Helvetica-Bold')
    txt(M,761,'Assembly thermal process summary  |  exported from local Reflow Profiler',8.6,'muted')
    rect(R-126,788,126,20,'blush',r=3)
    c.setFont('Helvetica-Bold',7);c.setFillColor(C('burg'))
    c.drawCentredString(R-63,794.2,'RECOMMEND PROCESS')
    rt(R,764,'A4  /  1 PAGE',7.4,'primary','Helvetica-Bold')
    line(M,747,R,747,lw=1)

    section(731,'PCB CHARACTERISTICS','Values supplied by the operator')
    rect(M,631,INNER,84,'soft',stroke='line')
    length, width = pcb.get('length_mm'), pcb.get('width_mm')
    dimensions = (f'{float(length):g} x {float(width):g} mm' if length is not None and width is not None else 'Not supplied')
    fields=[
        ('ASSEMBLY',_label(pcb.get('board_number'))),
        ('THICKNESS',f"{float(pcb.get('thickness_mm', 1.6)):g} mm"),
        ('LAYERS',str(pcb.get('layer_count',4))),
        ('COPPER',f"{float(pcb.get('copper_oz',1)):g} oz / ft2"),
        ('MATERIAL',_label(pcb.get('material'))),
        ('SOLDER ALLOY',_label(pcb.get('solder_alloy'))),
        ('FINISH',_label(pcb.get('finish'))),
        ('DIMENSIONS',dimensions),
    ]
    cell=INNER/4
    for i,(label,val) in enumerate(fields):
        col, row=i%4,i//4
        x=M+cell*col+12;y=693-row*41
        txt(x,y,label,7.1,'muted','Helvetica-Bold')
        txt(x,y-17,val,9.2,'burg','Helvetica-Bold',maxwidth=cell-20)
    for i in range(1,4):line(M+i*cell,640,M+i*cell,704,lw=.6)
    line(M+8,673,R-8,673,lw=.6)

    section(614,'THERMAL PROFILE','Selected curve at current weighting; uploaded reference dashed')
    rect(M,351,INNER,252,'white',stroke='line')
    plot_left,plot_right,plot_bottom,plot_top=M+39,R-13,389,560
    chartwidth=plot_right-plot_left;chartheight=plot_top-plot_bottom
    maxsec=max(380,ceil(max(profile[-1][0],data['reference'][-1][0])/20)*20)
    maxtemp=max(270,ceil(max(max(p[1] for p in profile),max(p[1] for p in data['reference']))/10)*10)
    X=lambda t:plot_left+t/maxsec*chartwidth
    Y=lambda temp:plot_bottom+temp/maxtemp*chartheight
    for i,(key,name) in enumerate(ZONE_LABELS):
        if key not in zones:continue
        a,b=zones[key]
        c.setFillColor(C('#f7f0f2' if i%2==0 else '#fbf7f8'))
        c.rect(X(a),plot_bottom,max(0,X(b)-X(a)),chartheight,fill=1,stroke=0)
        c.setFillColor(C('primary'));c.setFont('Helvetica-Bold',7)
        c.drawCentredString((X(a)+X(b))/2,572,name.replace(' zone',''))
    for temp in (0,50,100,150,200,250):
        yy=Y(temp);line(plot_left,yy,plot_right,yy,lw=.55)
        rt(plot_left-7,yy-2.5,str(temp),6.9,'muted')
    for t in range(0,int(maxsec)+1,20):
        xx=X(t)
        if t%40==0:
            line(xx,plot_bottom,xx,plot_top,lw=.35)
            txt(xx-4,377,str(t),6,'muted')
        else:line(xx,plot_bottom-2,xx,plot_bottom,'muted',.35)
    txt(plot_left,581,'Temperature (C)',7.5,'muted','Helvetica-Bold')
    rt(plot_right,365,'Time (seconds)',7.2,'muted')
    liquidus=data.get('liquidus')
    if liquidus is not None:
        yy=Y(liquidus)
        c.setStrokeColor(C('primary'));c.setDash(4,3);c.setLineWidth(.75)
        c.line(plot_left,yy,plot_right,yy);c.setDash()
        rt(plot_right-2,yy+4,f'Liquidus {liquidus:g} C',6.7,'primary','Helvetica-Bold')
    def draw_profile(samples,color,dashed=False,lw=2):
        p=c.beginPath()
        for i,(t,temp) in enumerate(samples):
            if i:p.lineTo(X(t),Y(temp))
            else:p.moveTo(X(t),Y(temp))
        c.setStrokeColor(C(color));c.setLineWidth(lw)
        if dashed:c.setDash(5,3)
        c.drawPath(p,stroke=1,fill=0)
        if dashed:c.setDash()
    draw_profile(profile,'accent',False,2.2)
    # Reference drawn last so its dashed segments remain visible even when
    # the weighted/selected line is identical to the reference.
    draw_profile(data['reference'],'primary',True,1.9)
    pt, peak=max(profile,key=lambda a:a[1]);px,py=X(pt),Y(peak)
    c.setFillColor(C('accent'));c.circle(px,py,2.8,stroke=0,fill=1)
    txt(min(px+6,plot_right-91),py+7,f'{peak:.1f} C / {pt:.0f} s',7.1,'burg','Helvetica-Bold')
    txt(M+11,354,'Selected profile (pink) / reference (dashed burgundy)',7.1,'muted',maxwidth=310)
    rt(R-12,354,f"{metrics['duration_s']:.0f} s  |  TAL {metrics['tal_s']:.0f} s" if metrics['tal_s'] is not None else f"{metrics['duration_s']:.0f} s  |  TAL N/A",7.2,'burg','Helvetica-Bold')

    section(336,'REFLOW PARAMETERS','Measured from selected curve and current zone boundaries')
    rect(M,209,INNER,119,'white',stroke='line',r=3)
    rect(M,305,INNER,23,'blush',r=3)
    columns=[M,M+124,M+223,M+313,R]
    for xx,lab in [(M+10,'ZONE'),(M+134,'TIME WINDOW'),(M+233,'DURATION'),(M+323,'TEMPERATURE / DETAIL')]:
        txt(xx,313,lab,7.2,'burg','Helvetica-Bold')
    def wind(name):
        return zones.get(name,[0,0])
    def shape_row(name):
        start,end=wind(name)
        first,last=temperature_at(profile,start),temperature_at(profile,end)
        if name=='tal':
            peak_t,peak_c=max(profile,key=lambda p:p[1]);detail=(f'Peak {peak_c:.0f} C at {peak_t:.0f} s' +
                    (f' / near-peak {metrics["near_peak_s"]:.0f} s' if metrics['near_peak_s'] is not None else ''))
        elif name=='cooling':
            detail=f'{first:.0f} - {last:.0f} C  /  max {metrics["cooling_c_per_s"]:.2f} C/s'
        elif name=='preheat':
            detail=f'{first:.0f} - {last:.0f} C  /  max {metrics["ramp_c_per_s"]:.2f} C/s'
        else:
            detail=f'{first:.0f} - {last:.0f} C'
        return f'{start:.0f} - {end:.0f} s',f'{end-start:.0f} s',detail
    for i,(key,name) in enumerate(ZONE_LABELS):
        bottom=281-i*24
        if i%2:
            c.setFillColor(C('soft'));c.rect(M+.5,bottom,INNER-1,24,stroke=0,fill=1)
        win,dur,detail=shape_row(key)
        txt(columns[0]+10,bottom+8,name,8.4,'burg','Helvetica-Bold')
        txt(columns[1]+10,bottom+8,win,8.0)
        txt(columns[2]+10,bottom+8,dur,8.0)
        txt(columns[3]+10,bottom+8,detail,7.8,maxwidth=INNER-320)
        if i<3:line(M+7,bottom,R-7,bottom,lw=.5)

    # Weighting: display requested split and effective applied influence separately.
    rect(M,161,INNER,39,'soft',stroke='line',r=3)
    txt(M+10,185,'PROFILE WEIGHTING',8.2,'burg','Helvetica-Bold')
    rt(R-10,185,f'Board {pcb_weight:g}%  /  Components {100-pcb_weight:g}%',9,'primary','Helvetica-Bold')
    bx,bw,by=M+10,INNER-20,171
    rect(bx,by,bw,5,'blush',r=2)
    c.setFillColor(C('primary'));c.rect(bx,by,bw*(pcb_weight/100),5,stroke=0,fill=1)
    c.setFillColor(C('accent'));c.rect(bx+bw*(pcb_weight/100),by,bw*(1-pcb_weight/100),5,stroke=0,fill=1)
    rt(R-10,163,f'Effective component influence: {data["effective_component_weight"]*100:.0f}%',6.2,'muted')

    section(146,'KEY COMPONENT CONTRIBUTORS','Five largest normalised MPN deviations')
    rect(M,22,INNER,116,'white',stroke='line',r=3)
    rect(M,119,INNER,19,'blush',r=3)
    txt(M+10,126,'RANK / PARAMETER',7,'burg','Helvetica-Bold')
    txt(M+161,126,'MPN  /  REFERENCES',7,'burg','Helvetica-Bold')
    rt(R-10,126,'MPN / MEAN / DIFFERENCE',7,'burg','Helvetica-Bold')
    for i in range(5):
        y=107-19*i
        if i%2:
            c.setFillColor(C('soft'));c.rect(M+.5,y-7,INNER-1,19,stroke=0,fill=1)
        if i<4: line(M+8,y-8,R-8,y-8,lw=.45)
        if i >= len(contributors):
            if i == 0:
                txt(M+10,y,'No comparable MPN outliers',8,'muted')
            continue
        row=contributors[i]
        txt(M+10,y,f"{i+1}. {row['measure']}",7.4,'burg',maxwidth=144)
        mpn_and_refs=row['mpn'] + (f" / {row['refs']}" if row['refs'] else '')
        txt(M+161,y,mpn_and_refs,7.0,'burg',maxwidth=191)
        rt(R-10,y,row['value'],7.1,'text','Helvetica-Bold',maxwidth=156)

    c.showPage();c.save()
    return output.getvalue()
