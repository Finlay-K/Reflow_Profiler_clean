(()=>{
'use strict';
const $=id=>document.getElementById(id);
const clamp=(n,lo,hi)=>Math.max(lo,Math.min(hi,n));
const fmt=n=>Number.isInteger(n)?String(n):String(n.toFixed(1));
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const params=[
 {key:'preheatTemp',name:'Ramp / preheat temperature',unit:'°C',type:'target'},
 {key:'preheatTime',name:'Preheat time',unit:'s',type:'target'},
 {key:'ramp',name:'Maximum ramp-up rate',unit:'°C/s',type:'max'},
 {key:'soakTemp',name:'Soak temperature window',unit:'°C',type:'intersection'},
 {key:'soakTime',name:'Soak duration',unit:'s',type:'intersection'},
 {key:'tal',name:'Time above liquidus (TAL)',unit:'s',type:'intersection'},
 {key:'peak',name:'Maximum peak temperature',unit:'°C',type:'max'},
 {key:'cooling',name:'Maximum cooling rate',unit:'°C/s',type:'max'},
 {key:'nearPeak',name:'Time within 5°C of peak',unit:'s',type:'max'}
];
let state={rows:[],analysed:false,specifications:{},supplier_results:{},extractions:{},overview:null,preview:null,message:''};
let working=false;
let appliedAgentRevision=-1;
let agentAutoMonitor=null;
let recalibrating=false;
let draftReviews={};
let chartSamples=[];
let chartMaxSeconds=600;
let chartYMax=260;
let runningAnalysis=false;
let progressTimer=null;
let progressPercent=0;
function updateProgress(percentage,message,active=false){
 progressPercent=clamp(Number(percentage)||0,0,100);
 $('progressfill').style.width=progressPercent+'%';
 $('progresslabel').textContent=progressPercent+'%';
 $('analysisprogress').setAttribute('aria-valuenow',String(progressPercent));
 $('progressmessage').textContent=message;
 $('progresswrap').classList.toggle('busy',active);
}
async function pollProgress(){
 try{
  const result=await request('/api/progress');
  if(!runningAnalysis)return;
  updateProgress(result.percent??0,result.message||'Analysing…',result.phase!=='complete');
 }catch(_){ /* Keep last confirmed percentage; request() will report final failure. */ }
}
function startProgress(){
 runningAnalysis=true;
 updateProgress(0,'Starting component analysis…',true);
 if(progressTimer!==null)clearInterval(progressTimer);
 progressTimer=setInterval(pollProgress,400);
}
function stopProgress(success){
 runningAnalysis=false;
 if(progressTimer!==null){clearInterval(progressTimer);progressTimer=null;}
 updateProgress(success?100:progressPercent,success?'Analysis complete':'Analysis failed',false);
}

async function request(path, data=null, contentType=null, headers={}){
 const opts={method:data===null?'GET':'POST',headers:{...headers}};
 if(data!==null){opts.body=data;opts.headers['Content-Type']=contentType||'application/octet-stream';}
 const response=await fetch(path,opts);
 const result=await response.json();
 if(!response.ok)throw Error(result.error||'Request failed');
 return result;
}
function stateFrom(result, updateInputs=false){
 state=result;
 if(updateInputs)applyBoard(result.pcb||{});
 const rev=Number(result.agent_revision??-1);
 if(rev>=0 && rev!==appliedAgentRevision && result.agent_decision){
   appliedAgentRevision=rev;
   $('weight').value=String(result.agent_decision.board_weight);
 }
 render();
}
function renderAgentDecision(){
 const d=state.agent_decision||{};
 const run=state.agent_run||{};
 const type=run.backend==='langgraph'?'LangGraph':(run.backend==='stdlib_fallback'?'Python fallback':'Not started');
 $('agentbackend').textContent=type+' · '+(run.status||'idle');
 $('agentweights').textContent=`PCB ${d.board_weight??100}% / Components ${d.component_weight??0}%`;
 $('agentrationale').textContent=(d.reason||'Awaiting reviewed MPN values.')+' '+(run.message||'');
 $('applyagentweight').disabled=!d.available||working||recalibrating;
 $('recalibrateagent').disabled=working||recalibrating||!(state.rows||[]).length||!!state.busy;
 $('agentpriority').disabled=working||recalibrating||!!state.busy;
 if(!recalibrating)$('agentpriority').value=state.agent_focus||'';
 $('agentthinking').classList.toggle('active',recalibrating);
 const names={soak_duration:'Soak duration',soak_temperature:'Soak temperature',peak_temperature:'Peak temperature',
 near_peak:'Time within 5°C of peak',tal:'Time above liquidus',preheat_temperature:'Preheat temperature',
 pcb_thickness:'PCB thickness',pcb_layers:'PCB layers',ramp_cooling:'Ramp and cooling',time_to_peak:'Time to peak'};
 const ranks=d.ranks||[];
 $('agentreasons').innerHTML=ranks.length?ranks.map((r,i)=>`<div class="agentreason"><b>${i+1}. ${esc(names[r.key]||r.key)}</b>
 <p>Reference: ${esc(r.reference)} · MPN requirement: ${esc(r.target)}</p>
 <p>Normalised deviation: ${esc(r.initial_deviation)} · Priority: ${esc(r.importance)}/10 · Score: ${esc(r.priority_score)}</p>
 <p>${esc(r.explanation)}</p>${r.leading_mpn?`<p>Key MPN: <b>${esc(r.leading_mpn)}</b>${r.references?.length?` · Ref: ${esc(r.references.join(', '))}`:''}</p>`:''}</div>`).join(''):'<p class="micro">No supported component deviation requires a weighting adjustment.</p>';
 $('agentwarnings').textContent=(d.warnings||[]).join(' ')||'Reviewed manufacturer limits are mandatory. Scores and normalisation scales are provisional; generated curves are not validated oven recipes.';
 const f=d.focus_parameter;
 $('agentfocusnote').textContent=f
  ?(d.focus_applied
     ?`Original recommendation: PCB ${d.automatic_board_weight}% / Components ${d.automatic_component_weight}%. Reconsidered with ${names[f]||f} prioritised: PCB ${d.board_weight}% / Components ${d.component_weight}%. The original top-three ranking and importance scores are unchanged.`
     :`No actionable deviation for ${names[f]||f}; original recommendation retained. The top-three ranking is unchanged.`)
  :'Automatic mode uses the original ten importance scores and normalised deviations.';
}
async function waitForAgentRun(){
 if(agentAutoMonitor!==null)clearInterval(agentAutoMonitor);
 let polling=false;
 agentAutoMonitor=setInterval(async()=>{
  if(polling)return;
  polling=true;
  try{
   const p=await request('/api/progress');
   updateProgress(p.percent||0,p.message||'Agent retrieval',p.phase!=='complete'&&p.phase!=='error');
   if(p.phase==='complete'||p.phase==='error'){
    clearInterval(agentAutoMonitor);agentAutoMonitor=null;
    const full=await request('/api/state');stateFrom(full);
   }
  }catch(_){/* Retain last reported progress until connection returns. */}
  finally{polling=false;}
 },650);
}

function sourced(r){return state.specifications[(r.mpn||'').trim().toUpperCase()]||null;}
function supplierResult(r){return state.supplier_results[(r.mpn||'').trim().toUpperCase()]||{};}
function status(r){
 if(!r.mpn)return ['missing','No MPN'];
 const src=sourced(r);
 if(src){
  const isSaved=(state.library_matches||[]).includes(r.mpn.trim().toUpperCase());
  const n=Object.keys(src.spec||{}).length;
  const alloy=src.alloy||'any';
  const selected=$('alloy').value==='SAC305 (lead-free)'?'lead-free':($('alloy').value==='Sn63/Pb37'?'leaded':'unspecified');
  if(alloy!=='any' && alloy!==selected)return ['partial',isSaved?'Library · other alloy':'Reviewed · other alloy'];
  return [n===9?'success':'partial',(isSaved?'Library':'Reviewed')+(n===9?' · full':' · partial')];
 }
 if(!state.analysed)return ['pending','Not checked'];
 const supplier=supplierResult(r);
 if(supplier.status==='matched')return [state.extractions?.[(r.mpn||'').trim().toUpperCase()]?.status==='extracted_unverified'?'partial':'pending',state.extractions?.[(r.mpn||'').trim().toUpperCase()]?.status==='extracted_unverified'?'PDF values · review':'Matched · no limits'];
 if(supplier.status==='candidate_review')return ['partial','Possible MPN · review'];
 if(supplier.status==='not_found')return ['missing','Not found'];
 if(supplier.status==='error')return ['error',supplier.message?.includes('HTTP 401')||supplier.message?.includes('HTTP 403')?'API key rejected':'Supplier error'];
 if(supplier.status==='unconfigured')return ['missing','No API key'];
 if(supplier.status==='skipped')return ['missing','Not searched'];
 return ['missing','No reflow data'];
}
function constraintFor(key){return state.overview?.constraints?.find(p=>p.key===key)||null;}
function availableFor(key){const p=constraintFor(key);return p?.status==='available'?p.value:null;}
function has(key){return !!constraintFor(key)?.contributors;}
function safeHttpsLink(link){
 try{const u=new URL(link);return u.protocol==='https:'?u.href:null;}catch{return null;}
}
function supplierLink(r){return safeHttpsLink(supplierResult(r).datasheet_url||'');}
function fallbackLink(r){
 const link=safeHttpsLink(supplierResult(r).alldatasheet_url||'');
 if(!link)return null;
 const host=new URL(link).hostname.toLowerCase();
 return ['www.alldatasheet.com','www.alldatasheet.net'].includes(host)?link:null;
}
function linkFor(r){return supplierLink(r)||fallbackLink(r);}

function render(){
 renderAgentDecision();
 const saved=state.saved_pcbs||[];
 const selector=$('savedpcb');
 const selectedId=selector.value;
 const options='<option value="">Last saved board</option>'+saved.map(p=>
  `<option value="${esc(p.id)}">${esc(p.board_number)} · ${esc(p.thickness_mm)} mm · ${esc(p.layer_count)} layers</option>`).join('');
 if(selector.innerHTML!==options){
  selector.innerHTML=options;
  if(saved.some(p=>p.id===selectedId))selector.value=selectedId;
 }
 selector.disabled=working;
 $('savepcb').disabled=working;
 $('loadpcb').disabled=working;
 $('clearpcb').disabled=working;
 const rows=state.rows||[];
 $('rowcount').textContent=rows.length?`${rows.length} line item${rows.length===1?'':'s'}`:'No BoM loaded';
 $('runlookup').disabled=working||!rows.length;
 $('uploadbtn').disabled=working;
 $('specuploadbtn').disabled=working||!rows.length;
 $('runlookup').textContent=runningAnalysis?'Processing…':'Run analysis';
 $('uploadmsg').textContent=state.message||'';
 const found=Object.values(state.supplier_results||{});
 $('connectionstatus').textContent=state.analysed&&found.length ? `Supplier: ${found.filter(r=>r.status==='matched').length}/${found.length} matched` :
  (state.api_configured?'Supplier: local key configured':($('supplierkey').value.trim()?'Supplier: key entered':'Supplier: no key')); 
 if(state.pdf_supported===false){$('extractpdf').title='Install optional pypdf to enable PDF text extraction';}
 const o=state.overview;
 $('k-lines').textContent=o?.lines??'';
 $('k-usable').textContent=o?.usable??'';
 $('k-excluded').textContent=o?.excluded??'';
 $('k-coverage').textContent=o?`${o.coverage}%`:'';
 $('bomrows').innerHTML=rows.map((r,i)=>{
  const href=linkFor(r), mpn=esc(r.mpn||'—');
  const title=supplierLink(r)?'Open supplier datasheet':'Find part on AllDatasheet (manual search; unverified)';
  const mpnContent=href?`<a href="${esc(href)}" target="_blank" rel="noopener noreferrer" title="${title}">${mpn}</a>`:mpn;
  const vendor=supplierResult(r).manufacturer||'';
  return `<tr><td title="${esc(r.item||i+1)}">${esc(r.item||i+1)}</td><td title="${esc(r.stock||'')}">${esc(r.stock||'—')}</td><td class="desc" title="${esc(r.description||'')}">${esc(r.description||'—')}</td><td>${esc(r.qty||'—')}</td><td title="${esc(r.ref||'')}">${esc(r.ref||'—')}</td><td title="${esc(r.notes||'')}">${esc(r.notes||'—')}</td><td class="mpn" title="${esc([r.mpn||'',vendor].filter(Boolean).join(' · '))}">${mpnContent}</td></tr>`;
 }).join('')||'<tr><td colspan="7">No BoM loaded. Upload an Excel, CSV or TSV file.</td></tr>';
 $('constraints').innerHTML=params.map(p=>{
   const d=constraintFor(p.key);let value='N/A',explain='No data — excluded';
   if(d?.status==='conflict'){value='CONFLICT';explain='Manufacturer limits do not overlap';}
   else if(d?.status==='available'){
     const v=d.value;value=typeof v==='number'?`${p.type==='target'?'':'≤ '}${fmt(v)} ${p.unit}`:`${fmt(v[0])}–${fmt(v[1])} ${p.unit}`;
     explain=d.explain;
   }
   const contributors=d?.contributors||0;
   const mean=d?.mean;
   const meanLabel=mean==null?'N/A':Array.isArray(mean)?`${fmt(mean[0])}–${fmt(mean[1])} ${p.unit}`:`${fmt(mean)} ${p.unit}`;
   return `<tr><td>${esc(p.name)}</td><td class="${!d||d.status==='missing'?'muted':''}">${value}</td><td>${esc(meanLabel)}</td><td>${contributors} unique MPN${contributors===1?'':'s'}</td><td>${esc(explain)}</td></tr>`;
 }).join('');
 // Show supplier search diagnostics even when PDF extraction is disabled.
 const extractionMpns=[...new Set([...rows.map(r=>r.mpn?.trim().toUpperCase()).filter(Boolean),...Object.keys(state.supplier_results||{}),...Object.keys(state.extractions||{})])];
 $('applyreviews').disabled = working || !rows.length;
 $('exportmpn').disabled = working;
 $('librarycount').textContent = `${state.library?.mpns??0} MPN(s) saved · ${(state.library_matches||[]).length} matched this BoM · ${state.library?.revisions??0} revisions`;

 const previousScrollTop=$('componentviewport').scrollTop;
 $('extractions').innerHTML=extractionMpns.length ? extractionMpns.map(mpn=>{
  const f=state.extractions?.[mpn]||{},supplier=state.supplier_results?.[mpn]||{}, reflow=f.reflow||{};
  const record=draftReviews[mpn] || state.specifications?.[mpn] || {};
  const spec=record.spec||{};
  const num=(key,sub=null,placeholder='')=>{
   const v= sub===null ? spec[key] : (spec[key]||[])[sub];
   return `<input class="reflow-number" type="number" min="0" step="any" placeholder="${esc(placeholder)}" value="${v===undefined||v===null?'':esc(v)}" data-mpn="${esc(mpn)}" data-field="${key}" ${sub===null?'':`data-index="${sub}"`} aria-label="${esc(mpn+' '+key+(sub===null?'':sub===0?' minimum':' maximum'))}">`;
  };
  const pair=(key,suggestions)=>`<div class="numberpair">${num(key,0,suggestions?.[0]||'min')}<span>–</span>${num(key,1,suggestions?.[1]||'max')}</div>`;
  const rangeSuggestion=key=>{const m=String(reflow[key]||'').match(/(\d+(?:\.\d+)?)\s*[–-]\s*(\d+(?:\.\d+)?)/);return m?[m[1],m[2]]:null;};
  const supplierPdf=safeHttpsLink(f.source_url||supplier.datasheet_url||'');
  const fallback=safeHttpsLink(supplier.alldatasheet_url||'');
  const trustedFallback=fallback&&['www.alldatasheet.com','www.alldatasheet.net'].includes(new URL(fallback).hostname.toLowerCase())?fallback:null;
  // Open PDF uses the saved source, automatically extracted URL or supplier URL.
  // AllDatasheet is a manual lookup, not a confirmed PDF, and stays a separate link.
  const details=f.snippet||f.warning||supplier.message||supplier.note||'';
  const originalSource=record.source ?? (supplierPdf||'');
  const pdfUrl=safeHttpsLink(originalSource)||supplierPdf;
  const fallbackHtml=trustedFallback?`<a href="${esc(trustedFallback)}" target="_blank" rel="noopener noreferrer">AllDatasheet lookup</a>`:'';
  const mode=record.alloy||'any';
  const candidateList=Object.entries(reflow).map(([k,v])=>`${k}: ${v}`).join(' · ');
  const candidateInfo=candidateList?`<div class="candidates" title="${esc(candidateList)}">Extracted suggestion (review first): ${esc(candidateList.slice(0,240))}</div>`:'';
  const note=details?`<div class="candidates" title="${esc(details)}">${esc(details.slice(0,170))}</div>`:'';
  const selected=v=>mode===v?' selected':'';
  const peakHint=String(reflow.tp_c||'').match(/\d+(?:\.\d+)?/g)?.at(-1)||'';
  const rampHint=String(reflow.ramp_up_c_per_s||'').match(/\d+(?:\.\d+)?/)?.[0]||'';
  const coolHint=String(reflow.cool_down_c_per_s||'').match(/\d+(?:\.\d+)?/)?.[0]||'';
  const nearHint=String(reflow.time_within_5c_of_tp_s||'').match(/\d+(?:\.\d+)?/)?.[0]||'';
  const fromLibrary=(state.library_matches||[]).includes(mpn);
  const hasApplied=Boolean(state.specifications?.[mpn]);
  const displayStatus=fromLibrary?(hasApplied?'Loaded from SQLite · reviewed':'Saved in SQLite · not applied'):(hasApplied?'Reviewed · applied':(f.status||supplier.status||'Not checked'));
  return `<tr>
    <td><b>${esc(mpn)}</b><span class="rowstatus">${esc(displayStatus)}</span></td>
    <td>${num('preheatTemp')}</td>
    <td>${num('preheatTime')}</td>
    <td>${pair('soakTemp',rangeSuggestion('soak_temp_c'))}</td>
    <td>${pair('soakTime',rangeSuggestion('soak_time_s'))}</td>
    <td>${num('ramp',null,rampHint)}</td>
    <td>${pair('tal',rangeSuggestion('tal_s'))}</td>
    <td>${num('peak',null,peakHint)}</td>
    <td>${num('nearPeak',null,nearHint)}</td>
    <td>${num('cooling',null,coolHint)}</td>
    <td><div class="source-details"><input class="reviewsource" type="text" maxlength="2000" data-mpn="${esc(mpn)}" data-source="yes" value="${esc(originalSource)}" placeholder="Manufacturer PDF URL / page / figure" aria-label="${esc(mpn)} source reference">
       <div class="datasheet-links">${fallbackHtml}</div>
       <button type="button" class="btn" data-openpdf="${esc(mpn)}" data-pdf-url="${esc(supplierPdf||'')}" ${pdfUrl?'':'disabled title="No PDF URL available — use AllDatasheet lookup or enter a PDF URL"'}>Open PDF</button>
       ${f.local_document?`<div class="rowstatus">File inspected: ${esc(f.local_document)}</div>`:''}
       ${candidateInfo}${note}
      <select class="review-select" data-mpn="${esc(mpn)}" data-alloy="yes" aria-label="${esc(mpn)} solder applicability"><option value="any"${selected('any')}>Any / shared</option><option value="lead-free"${selected('lead-free')}>Lead-free</option><option value="leaded"${selected('leaded')}>Leaded</option></select></div></td>
    <td><label class="incorporate-mpn"><input class="reviewcheck" type="checkbox" data-mpn="${esc(mpn)}" data-approved="yes" ${record.reviewed||record.approved?'checked':''}>Incorporate</label></td>
  </tr>`;
 }).join('') : '<tr><td colspan="12">Upload a BoM to edit and review component reflow values.</td></tr>';
 $('componentviewport').scrollTop=previousScrollTop;
 updateChart();
}
function optionalNumber(id){return $(id).value.trim()===''?null:Number($(id).value);}
function applyBoard(pcb){
 if(!pcb)return;
 const fields={thickness:pcb.thickness_mm??1.6,copper:pcb.copper_oz??1,layers:pcb.layer_count??4,
  alloy:pcb.solder_alloy||'SAC305 (lead-free)',boardnumber:pcb.board_number||'',
  boardlength:pcb.length_mm??'',boardwidth:pcb.width_mm??'',material:pcb.material||'',
  finish:pcb.finish||'',tg:pcb.tg_c??'',boardnotes:pcb.notes||''};
 for(const [id,v] of Object.entries(fields)) $(id).value=String(v);
}
function boardData(){
 const t=Number($('thickness').value),c=Number($('copper').value),l=Number($('layers').value),alloy=$('alloy').value;
 $('boardtext').textContent=`${fmt(t)} mm · ${fmt(c)} oz copper · ${l} layers · ${alloy}`;
 return {thickness_mm:t,copper_oz:c,layer_count:l,solder_alloy:alloy,
  board_number:$('boardnumber').value,length_mm:optionalNumber('boardlength'),
  width_mm:optionalNumber('boardwidth'),material:$('material').value,
  finish:$('finish').value,tg_c:optionalNumber('tg'),notes:$('boardnotes').value};
}
// Interpolate the two curves calculated by the server.
function updateChart(){
 boardData();
 const boardWeight=Number($('weight').value);
 const preview=state.preview;
 const available=Boolean(preview?.component_available);
 const componentWeight=available?1-boardWeight/100:0;
 $('weightlabel').textContent=`${boardWeight}% PCB / ${100-boardWeight}% components`;
 $('effectiveweight').textContent=`${Math.round(componentWeight*100)}%`;
 $('weightnote').textContent=available
  ?(preview.component_changed
    ?'Slider blends the measured 1.6 mm reference with an unvalidated mean-informed candidate. Blended curves are NOT guaranteed to meet hard limits.'
    :'The current component constraints do not change the reference curve; weighting has no visible effect.')
  :'No reviewed numerical component limits. The uploaded 1.6 mm reference is displayed regardless of weighting.';
 if(!preview?.board?.length||!preview?.component?.length)return;
 // Python provides the exact measured reference and component-informed curve,
 // in minutes. Arrays have matching samples from the reference CSV.
 chartSamples=preview.board.map(([bt,temp],i)=>[
  60*(bt*(1-componentWeight)+preview.component[i][0]*componentWeight),
  temp*(1-componentWeight)+preview.component[i][1]*componentWeight]);
 chartMaxSeconds=Math.max(20,Math.ceil(Math.max(chartSamples.at(-1)[0],60*preview.board.at(-1)[0])/20)*20);
 const x=t=>60+clamp(t,0,chartMaxSeconds)/chartMaxSeconds*856;
 chartYMax=Math.max(260,Math.ceil(Math.max(...chartSamples.map(p=>p[1]),...preview.board.map(p=>p[1]))/20)*20);
 const y=t=>254-clamp(t,0,chartYMax)/chartYMax*230;
 const gy=[],labels=[];
 for(let i=0;i<=5;i++){
   const temp=chartYMax*i/5,py=y(temp);
   gy.push(`<line x1="60" y1="${py.toFixed(1)}" x2="916" y2="${py.toFixed(1)}" stroke="#e6d3d9" stroke-width="1"/>`);
   labels.push(`<text x="48" y="${(py+4).toFixed(1)}" text-anchor="end" fill="#57001a" font-size="11">${fmt(temp)}°C</text>`);
 }
 $('ygrid').innerHTML=gy.join('');$('ylabels').innerHTML=labels.join('');
 // Stage windows are referenced to the original 0–380 s trace; changes in
 // preheat/soak/TAL durations move the candidate window edges. These bands
 // do not claim the true physical TAL is equal to the nominal time zone.
 const zoneNames=[['preheat','Preheat'],['soak','Soak'],['tal','TAL'],['cooling','Cooling']];
 const zoneMarkup=[];
 const zoneSummary=[];
 for(const [name,label] of zoneNames){
  const zone=preview.zone_intervals?.[name];
  if(!zone)continue;
  const [a,b]=zone.reference.map((v,i)=>v*(1-componentWeight)+zone.candidate[i]*componentWeight);
  const left=x(a),right=x(b);
  zoneMarkup.push(`<rect x="${left.toFixed(1)}" y="24" width="${Math.max(0,right-left).toFixed(1)}" height="230" fill="#e6d3d9" fill-opacity=".35"/>`);
  zoneMarkup.push(`<text x="${((left+right)/2).toFixed(1)}" y="18" text-anchor="middle" font-size="10" fill="#871235">${label}</text>`);
  zoneSummary.push(`<span>${label}: <b>${a.toFixed(0)}–${b.toFixed(0)} s</b></span>`);
 }
 $('zonebands').innerHTML=zoneMarkup.join('');
 $('zonelegend').innerHTML=zoneSummary.join('');
 const makePath=samples=>samples.map((v,i)=>(i?'L':'M')+x(v[0]).toFixed(2)+','+y(v[1]).toFixed(2)).join(' ');
 const path=makePath(chartSamples);
 $('profileline').setAttribute('d',path);
 $('referenceline').setAttribute('d',makePath(preview.board.map(([t,temp])=>[60*t,temp])));
 $('profilearea').setAttribute('d',`${path} L${x(chartSamples.at(-1)[0]).toFixed(1)},254 L60,254 Z`);
 $('previewpeak').textContent=`${fmt(Math.max(...chartSamples.map(p=>p[1])))}°C`;
 $('meanpeak').textContent=preview.mean_peak_c==null?'N/A':`${fmt(preview.mean_peak_c)}°C`;
 $('previewtime').textContent=`${(chartSamples.at(-1)[0]/60).toFixed(1)} min`;
 const boardMatched=Boolean(preview.board_reference_match);
 $('profilebadge').textContent=boardMatched?'reference · 1.6 mm reference':'Reference only · board differs';
 const notices=[];
 if(!boardMatched)notices.push('This PCB does not match the 1.6 mm / assumed 4-layer SAC305 reference. A board-specific measured profile is required.');
 if(preview.adjustments?.length)notices.push(`Candidate modifications: ${preview.adjustments.join('; ')}.`);
 else if(available)notices.push('Reviewed component constraints do not require modifying the supplied baseline at the evaluated parameters.');
 else notices.push('Displaying the measured 1.6 mm reference with no component adjustments.');
 if(preview.warnings?.length)notices.push(preview.warnings.join(' '));
 $('profilestatus').textContent=notices.join(' ');
 // Time axis ticks are 20 seconds apart.
 const ticks=[];
 for(let seconds=0;seconds<=chartMaxSeconds;seconds+=20){
  const xp=x(seconds).toFixed(1),major=seconds%60===0;
  ticks.push(`<line x1="${xp}" y1="24" x2="${xp}" y2="254" stroke="#e6d3d9" stroke-opacity="${major?.68:.35}" stroke-width="1"/>`);
  ticks.push(`<text x="${xp}" y="272" text-anchor="end" transform="rotate(-48 ${xp} 272)" fill="#57001a" font-size="9">${seconds}</text>`);
 }
 ticks.push('<text x="930" y="299" text-anchor="end" fill="#57001a" font-size="11">seconds</text>');
 $('xticks').innerHTML=ticks.join('');
 const liq=preview.liquidus_display_c;
 $('liquidusline').style.display=liq==null?'none':'';
 $('liquiduslabel').style.display=liq==null?'none':'';
 if(liq!=null){$('liquidusline').setAttribute('y1',y(liq));$('liquidusline').setAttribute('y2',y(liq));$('liquiduslabel').setAttribute('y',y(liq)-7);$('liquiduslabel').textContent=`Liquidus ${liq}°C`;}
 $('charttooltip').setAttribute('visibility','hidden');
}
function chartMove(event){
 if(!chartSamples.length)return;
 const svg=$('profilechart');
 const pt=svg.createSVGPoint();pt.x=event.clientX;pt.y=event.clientY;
 const local=pt.matrixTransform(svg.getScreenCTM().inverse());
 const px=clamp(local.x,60,916);
 const secs=(px-60)/856*chartMaxSeconds;
 let temp=chartSamples.at(-1)[1];
 for(let i=1;i<chartSamples.length;i++){
  const [s0,t0]=chartSamples[i-1],[s1,t1]=chartSamples[i];
  if(secs<=s1){temp=t0+(t1-t0)*clamp((secs-s0)/(s1-s0),0,1);break;}
 }
 const py=254-clamp(temp,0,chartYMax)/chartYMax*230;
 const tooltip=$('charttooltip');tooltip.setAttribute('visibility','visible');
 $('chartcursor').setAttribute('x1',px);$('chartcursor').setAttribute('x2',px);
 $('chartdot').setAttribute('cx',px);$('chartdot').setAttribute('cy',py);
 const tx=clamp(px+12,62,778),ty=clamp(py-40,24,229);
 $('charttipbox').setAttribute('x',tx);$('charttipbox').setAttribute('y',ty);
 $('charttiptext').setAttribute('x',tx+7);$('charttiptext').setAttribute('y',ty+17);
 $('charttiptext').textContent=`${secs.toFixed(0)} sec · ${temp.toFixed(1)}°C`;
}
$('chartcapture').addEventListener('pointermove',chartMove);
$('chartcapture').addEventListener('pointerleave',()=>$('charttooltip').setAttribute('visibility','hidden'));
async function syncBoard(){
 if(working)return;
 const input=boardData();
 try{
  const result=await request('/api/pcb',JSON.stringify(input),'application/json');
  stateFrom(result);
 }catch(e){state.message=`Board configuration error: ${e.message}`;render();}
}
async function action(callback){
 if(working)return;
 working=true;render();
 try{const result=await callback();stateFrom(result);}
 catch(e){state.message=`Error: ${e.message}`;render();}
 finally{working=false;render();}
}
$('supplierkey').addEventListener('input',render);
$('runlookup').addEventListener('click',async()=>{
 if(working)return;
 working=true;startProgress();render();
 try{
  const result=await request('/api/analyse',JSON.stringify({api_key:$('supplierkey').value,extract_pdfs:$('extractpdf').checked}), 'application/json');
  stateFrom(result);stopProgress(true);
 }catch(e){state.message=`Analysis error: ${e.message}`;stopProgress(false);}
 finally{working=false;render();}
});
$('uploadbtn').addEventListener('click',()=>$('fileinput').click());
$('fileinput').addEventListener('change',async e=>{
 const file=e.target.files?.[0];if(!file)return;
 if(!/\.(csv|tsv|txt|xlsx|xlsm)$/i.test(file.name)){state.message='Please provide XLSX, XLSM, CSV or TSV.';render();e.target.value='';return;}
 draftReviews={};await action(async()=>request('/api/bom',await file.arrayBuffer(),null,{'X-Supplier-API-Key':$('supplierkey').value,'X-Extract-PDF':$('extractpdf').checked?'1':'0'}));
 if(state.busy)waitForAgentRun();
 $('reviewstatus').textContent=(state.library_matches||[]).length
  ?`${state.library_matches.length} reviewed MPN(s) automatically loaded from SQLite. Values and profile constraints updated; no API request needed.`
  :'No reviewed SQLite MPN matches. Use Run analysis or enter specifications manually.';
 updateProgress(0,state.busy?'Automatic agent lookup running':'Ready',!!state.busy);
 e.target.value='';
});
$('specuploadbtn').addEventListener('click',()=>$('specfileinput').click());
$('specfileinput').addEventListener('change',async e=>{
 const file=e.target.files?.[0];if(!file)return;
 if(!/\.(csv|tsv|txt)$/i.test(file.name)){state.message='Please provide a CSV or TSV file.';render();e.target.value='';return;}
 await action(async()=>request('/api/specs',await file.arrayBuffer()));
 e.target.value='';
});
['thickness','copper','layers','alloy','boardnumber','boardlength','boardwidth','material','finish','tg','boardnotes'].forEach(id=>$(id).addEventListener('change',syncBoard));
 $('savepcb').addEventListener('click',async()=>{await action(()=>request('/api/pcb/save',JSON.stringify({pcb:boardData()}),'application/json'));const board=state.pcb?.board_number||'';const found=(state.saved_pcbs||[]).find(p=>p.board_number===(board||'Default PCB'));if(found)$('savedpcb').value=found.id;});
 $('loadpcb').addEventListener('click',()=>action(async()=>{const id=$('savedpcb').value;const result=await request('/api/pcb/load',JSON.stringify({id}),'application/json');applyBoard(result.pcb);return result;}));
 $('clearpcb').addEventListener('click',()=>action(async()=>{const result=await request('/api/pcb/clear','');applyBoard(result.pcb);$('savedpcb').value='';return result;}));
$('weight').addEventListener('input',()=>{updateChart();$('weightnote').title='Manual override of agent recommendation';});
$('applyagentweight').addEventListener('click',()=>{if(!state.agent_decision)return;$('weight').value=state.agent_decision.board_weight;updateChart();});
$('recalibrateagent').addEventListener('click',async()=>{
 if(working||recalibrating)return;
 const priority=$('agentpriority').value;
 recalibrating=true;renderAgentDecision();
 const started=Date.now();
 try{
  const result=await request('/api/agent/recalibrate',JSON.stringify({priority}), 'application/json');
  // A short display dwell makes the feedback perceptible even for fast local
  // calculations; the computation itself is complete when the API responds.
  const delay=Math.max(0,550-(Date.now()-started));
  if(delay)await new Promise(resolve=>setTimeout(resolve,delay));
  stateFrom(result);
 }catch(e){state.message=`Recalibration error: ${e.message}`;}
 finally{recalibrating=false;render();}
});

const reviewFields=['preheatTemp','preheatTime','ramp','soakTemp','soakTime','tal','peak','cooling','nearPeak'];
function reviewedRows(){
 const mpns=[...new Set((state.rows||[]).map(r=>r.mpn?.trim().toUpperCase()).filter(Boolean))];
 return mpns.map(mpn=>{
  const inputs=[...$('extractions').querySelectorAll('[data-mpn]')].filter(el=>el.dataset.mpn===mpn);
  const get=(selector)=>inputs.find(el=>selector(el));
  const spec={};
  for(const key of reviewFields){
   const members=inputs.filter(el=>el.dataset.field===key);
   if(['soakTemp','soakTime','tal'].includes(key)){
    spec[key]=[0,1].map(i=>members.find(el=>el.dataset.index===String(i))?.value.trim()||'');
   }else spec[key]=members[0]?.value.trim()||'';
  }
  return {mpn,approved:!!get(el=>el.dataset.approved==='yes')?.checked,
   source:get(el=>el.dataset.source==='yes')?.value||'',
   alloy:get(el=>el.dataset.alloy==='yes')?.value||'any',spec};
 });
}
function saveReviewDrafts(){
 const list=reviewedRows();
 for(const row of list){
  const spec={};
  for(const [k,v] of Object.entries(row.spec)){
   if(Array.isArray(v)){if(v.some(Boolean))spec[k]=v;}
   else if(v!=='')spec[k]=v;
  }
  draftReviews[row.mpn]={...row,spec,reviewed:row.approved};
 }
}
// The count changes immediately with Incorporate selections. This is only a
// preview of eligible selections: the profile and SQLite change on Update profile.
function refreshIncorporatedCounts(){
 const rows=reviewedRows();
 const selectedAlloy=$('alloy').value==='SAC305 (lead-free)'?'lead-free':
   ($('alloy').value==='Sn63/Pb37'?'leaded':'unspecified');
 const validNumber=v=>v!=='' && v!==null && v!==undefined && Number.isFinite(Number(v));
 const usableSpec=spec=>reviewFields.some(key=>{
   const value=spec[key];
   if(Array.isArray(value))return value.length===2 && value.every(validNumber)
      && Number(value[0])<=Number(value[1]);
   return validNumber(value);
 });
 const eligible=rows.filter(row=>row.approved && row.source.trim() &&
   (row.alloy==='any'||row.alloy===selectedAlloy) && usableSpec(row.spec));
 const uniqueCount=rows.length;
 $('k-usable').textContent=String(eligible.length);
 $('k-excluded').textContent=String(uniqueCount-eligible.length);
 $('k-usable').title=`${eligible.length} distinct MPN(s) selected with numerical values and a source; click Update profile to apply`;
 $('reviewstatus').textContent=`${eligible.length} MPN(s) selected with usable data. Click Update profile to apply the selection to the graph.`;
}
$('extractions').addEventListener('input',event=>{
 if(!event.target.matches('input,select'))return;
 saveReviewDrafts();
 if(event.target.matches('[data-source]')){
   const tr=event.target.closest('tr');
   const button=tr?.querySelector('[data-openpdf]');
   if(button)button.disabled=!((safeHttpsLink(event.target.value)||safeHttpsLink(button.dataset.pdfUrl)));
 }
 refreshIncorporatedCounts();
});
$('extractions').addEventListener('change',event=>{
 if(!event.target.matches('input,select'))return;
 saveReviewDrafts();refreshIncorporatedCounts();
});
$('extractions').addEventListener('click',event=>{
 const button=event.target.closest('[data-openpdf]');
 if(!button||button.disabled)return;
 const source=button.closest('tr')?.querySelector('[data-source]')?.value;
 const url=safeHttpsLink(source)||safeHttpsLink(button.dataset.pdfUrl);
 if(url)window.open(url,'_blank','noopener,noreferrer');
});
$('applyreviews').addEventListener('click',async()=>{
 if(working)return;
 const payload=reviewedRows();
 saveReviewDrafts();
 working=true;
 try{
  const result=await request('/api/review',JSON.stringify({reviews:payload}),'application/json');
  draftReviews={};stateFrom(result);
  $('reviewstatus').textContent=`Updated: ${Object.keys(result.specifications||{}).length} incorporated MPN(s). Mean parameters and graph refreshed.`;
 }catch(e){$('reviewstatus').textContent='Update failed: '+e.message;}
 finally{working=false;render();}
});

$('exportprofilepdf').addEventListener('click',async()=>{
 if(working)return;
 const btn=$('exportprofilepdf');
 const old=btn.textContent;
 btn.disabled=true;btn.textContent='Preparing PDF…';
 try{
  const requestBody={board_weight:Number($('weight').value),pcb:boardData()};
  const response=await fetch('/api/pdf/export',{
   method:'POST',headers:{'Content-Type':'application/json'},
   body:JSON.stringify(requestBody)
  });
  if(!response.ok){
   let problem='PDF export failed';
   try{const error=await response.json();problem=error.error||problem;}catch(_){}
   throw Error(problem);
  }
  const blob=await response.blob();
  if(blob.type!=='application/pdf')throw Error('Unexpected export format');
  const url=URL.createObjectURL(blob);
  const link=document.createElement('a');
  link.href=url;link.download='Reflow_Profile_Breakdown.pdf';
  document.body.appendChild(link);link.click();link.remove();
  setTimeout(()=>URL.revokeObjectURL(url),10000);
 }catch(error){alert(`PDF export: ${error.message}`);}
 finally{btn.disabled=false;btn.textContent=old;}
});

$('exportmpn').addEventListener('click',async()=>{
 if(working)return;
 working=true;render();
 try{
  const result=await request('/api/library/export','');
  $('librarymsg').textContent=`Exported ${result.export.mpns} MPN(s) to data/MPN_reflow.csv; earlier revisions retained in SQLite.`;
  // Also let the user save a copy through the browser.
  const link=document.createElement('a');link.href='/api/library/download';link.download='MPN_reflow.csv';
  document.body.appendChild(link);link.click();link.remove();
  const updated=await request('/api/state');stateFrom(updated);
 }catch(e){$('librarymsg').textContent='Export failed: '+e.message;}
 finally{working=false;render();}
});

request('/api/state').then(r=>{stateFrom(r,true);if(r.busy)waitForAgentRun();}).catch(e=>{state.message=`Cannot reach local Python service: ${e.message}`;render();});
render();
})();
