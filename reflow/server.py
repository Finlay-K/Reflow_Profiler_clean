"""Serve the browser interface and API on the loopback address."""
from __future__ import annotations
import json
import os
import mimetypes
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from .bom import BomRow
from .pcb import PCBAttributes, parse_pcb
from .components import upload_bom, upload_specifications, lookup_components, extract_component_reflow
from .datasheets import pdf_support, inspect_uploaded_document, ocr_support
from .review import validate_reviews
from .library import ReflowStore
from urllib.parse import urlsplit, parse_qs
from .pcb_store import save_pcb, load_pcb, clear_pcb, list_saved_pcbs
from .aggregation import aggregate, preview_candidates
from .pdf_export import build_profile_pdf
from .agents.workflow import run_workflow, run_weighting_recalibration, LANGGRAPH_AVAILABLE
from .agents.weighting_agent import recommend
from .agents.importance import IMPORTANCE
from .agents.decision_log import record_decision

BASE = Path(__file__).resolve().parent.parent
MAX_BYTES = 2_000_000

class State:
    def __init__(self):
        self.lock = threading.RLock()
        self.library = ReflowStore()
        self.bom: list[BomRow] = []
        try:
            self.pcb = load_pcb()
        except (ValueError, OSError, TypeError):
            self.pcb = PCBAttributes()
        self.verified: dict = {}
        self.library_matches: list[str] = []
        self.results: dict = {}
        self.extractions: dict = {}
        self.pdf_requested = False
        self.analysed = False
        self.message = 'Upload a BoM to begin.'
        self.busy = False
        self.agent_revision = 0
        self.agent_focus = None
        self.agent_run = {'status':'idle','backend':'langgraph' if LANGGRAPH_AVAILABLE else 'stdlib_fallback', 'message':'No agent workflow has run yet.'}
        self.progress = {'phase': 'idle', 'done': 0, 'total': 0, 'percent': 0, 'message': 'Ready'}

    def progress_snapshot(self):
        with self.lock:
            return dict(self.progress)

    def snapshot(self):
        with self.lock:
            overview = aggregate(self.bom, self.verified, self.pcb) if self.analysed else None
            preview = preview_candidates(self.pcb, overview)
            decision = recommend(self.pcb, overview, preview, self.bom, self.verified,focus=self.agent_focus)
            return {'agent_decision':decision, 'agent_revision':self.agent_revision,
                    'agent_run':dict(self.agent_run), 'agent_focus':self.agent_focus,
                    'langgraph_available':LANGGRAPH_AVAILABLE,
                    'rows': [row.json() for row in self.bom], 'analysed': self.analysed,
                    'pcb': self.pcb.json(), 'saved_pcbs': list_saved_pcbs(),
                    'preview': preview,
                    'library_matches': list(self.library_matches),
                    'specifications': self.verified, 'supplier_results': self.results,
                    'extractions': self.extractions, 'pdf_supported': pdf_support(),
                    'pdf_requested': getattr(self, 'pdf_requested', False),
                    'ocr_supported': ocr_support(),
                    'api_configured': bool(os.environ.get('MOUSER_API_KEY', '').strip()),
                    'overview': overview, 'message': self.message, 'busy': self.busy,
                    'progress': dict(self.progress), 'library':self.library.stats()}

class LocalServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address=('127.0.0.1', 0), state=None):
        if address[0] != '127.0.0.1':
            raise ValueError('Local server must bind exclusively to 127.0.0.1')
        super().__init__(address, Handler)
        self.app = state if state is not None else State()

class Handler(BaseHTTPRequestHandler):
    server: LocalServer

    def log_message(self, format, *args):
        # Avoid logging request payloads / any credentials.
        return

    def _send(self, payload, code=200):
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(body)

    def _allowed(self):
        # Prevent DNS-rebinding / cross-site requests against localhost service.
        host = self.headers.get('Host','').split(':', 1)[0].lower()
        if host not in ('127.0.0.1', 'localhost'):
            return False
        origin = self.headers.get('Origin')
        if origin and origin != f'http://{self.headers.get("Host")}':
            return False
        return True

    def do_GET(self):
        if not self._allowed():
            return self._send({'error':'Disallowed local request'}, 403)
        if self.path == '/api/state':
            return self._send(self.server.app.snapshot())
        if self.path == '/api/progress':
            return self._send(self.server.app.progress_snapshot())
        if self.path == '/api/library/download':
            output = self.server.app.library.csv_path
            if not output.is_file():
                return self._send({'error':'CSV has not been exported yet'},404)
            body = output.read_bytes()
            self.send_response(200)
            self.send_header('Content-Type','text/csv; charset=utf-8')
            self.send_header('Content-Disposition','attachment; filename="MPN_reflow.csv"')
            self.send_header('Content-Length',str(len(body)))
            self.send_header('Cache-Control','no-store')
            self.send_header('X-Content-Type-Options','nosniff')
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == '/app.js':
            body = (BASE / 'web' / 'app.js').read_bytes()
            self.send_response(200)
            self.send_header('Content-Type', 'application/javascript; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path not in ('/', '/index.html'):
            return self._send({'error':'Not found'}, 404)
        body = (BASE / 'web' / 'index.html').read_bytes()
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(body)

    def _export_profile_pdf(self, raw):
        try:
            args = json.loads(raw or b'{}')
            if not isinstance(args, dict):
                raise ValueError('Invalid PDF export options')
            weight = args.get('board_weight', 80)
            s = self.server.app
            with s.lock:
                if s.busy:
                    return self._send({'error':'Analysis running - export after it completes'},409)
                # Optional current PCB details, validated using the same module
                # as the GUI. This ensures the downloaded report matches current
                # unsaved user inputs without writing a PCB file.
                pcb = parse_pcb(args['pcb']) if 'pcb' in args else s.pcb
                from .aggregation import aggregate, preview_candidates
                overview = aggregate(s.bom, s.verified, pcb) if s.analysed else None
                preview = preview_candidates(pcb, overview)
                pdf = build_profile_pdf(pcb.json(), list(s.bom), dict(s.verified), preview, weight)
            self.send_response(200)
            self.send_header('Content-Type','application/pdf')
            self.send_header('Content-Disposition','attachment; filename="Reflow_Profile_Breakdown.pdf"')
            self.send_header('Content-Length',str(len(pdf)))
            self.send_header('Cache-Control','no-store')
            self.send_header('X-Content-Type-Options','nosniff')
            self.end_headers()
            self.wfile.write(pdf)
        except ValueError as exc:
            return self._send({'error':str(exc)},400)
        except RuntimeError as exc:
            return self._send({'error':str(exc)},503)

    def do_POST(self):
        if not self._allowed():
            return self._send({'error':'Disallowed local request'}, 403)
        try:
            n = int(self.headers.get('Content-Length','0'))
            route = urlsplit(self.path).path
            cap = 12 * 1024 * 1024 if route == '/api/document' else MAX_BYTES
            if n < 0 or n > cap:
                raise ValueError(f'Upload exceeds the {cap // 1024 // 1024} MB limit')
            data = self.rfile.read(n)
            if route == '/api/pdf/export':
                return self._export_profile_pdf(data)
            if route == '/api/document':
                return self._inspect_local_document(data)
            if route == '/api/review':
                return self._review(data)
            if route == '/api/library/export':
                s = self.server.app
                with s.lock:
                    if s.busy:
                        return self._send({'error':'Analysis currently running'},409)
                    info = s.library.export_csv()
                return self._send({'export':info,'library':s.library.stats(),
                                   'message':'MPN_reflow.csv updated using all saved MPNs.'})
            if self.path == '/api/bom':
                return self._set_bom(data, self.headers.get('X-Supplier-API-Key',''), self.headers.get('X-Extract-PDF','0')=='1')
            if self.path == '/api/specs':
                return self._set_specs(data)
            if self.path in ('/api/pcb/save', '/api/pcb/load', '/api/pcb/clear'):
                return self._pcb_file_action(self.path, data)
            if self.path == '/api/pcb':
                try:
                    obj = json.loads(data)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    raise ValueError('Invalid PCB configuration JSON') from None
                return self._set_pcb(obj)
            if self.path == '/api/agent/recalibrate':
                return self._recalibrate_agent(data)
            if self.path == '/api/analyse':
                try:
                    obj = json.loads(data or b'{}')
                except (json.JSONDecodeError, UnicodeDecodeError):
                    raise ValueError('Invalid request JSON') from None
                return self._analyse(obj)
            return self._send({'error':'Not found'}, 404)
        except ValueError as exc:
            return self._send({'error':str(exc)},400)
        except Exception:
            # Secrets must not be exposed in exception messages.
            return self._send({'error':'Unexpected local application error'},500)

    def _recalibrate_agent(self, raw):
        """Apply an operator emphasis and choose a new weight from reviewed data."""
        try:
            payload=json.loads(raw or b'{}')
        except (ValueError, UnicodeDecodeError):
            raise ValueError('Invalid recalibration JSON') from None
        if not isinstance(payload,dict):
            raise ValueError('Recalibration request must be an object')
        focus=payload.get('priority') or None
        if focus is not None and (not isinstance(focus,str) or focus not in IMPORTANCE):
            raise ValueError('Unknown priority; choose a parameter from the list')
        s=self.server.app
        with s.lock:
            if s.busy:
                return self._send({'error':'Another analysis is running'},409)
            if not s.bom:
                return self._send({'error':'Upload a BoM before recalibrating'},400)
            # Preserve input when no data; the agent explicitly reports
            # whether the requested focus had usable evidence.
            decision,backend=run_weighting_recalibration(s.pcb,list(s.bom),dict(s.verified),focus)
            s.agent_focus=focus
            s.agent_revision+=1
            s.agent_run={'status':'complete','backend':backend,
                         'message':('Weighting recalibrated with selected priority.' if decision.get('focus_applied')
                                    else 'Recalibration complete; no actionable change for selected priority.')}
            s.message=decision['reason']
            result=s.snapshot()
            try:
                record_decision(decision,s.pcb,[r.mpn for r in s.bom],backend)
            except OSError:
                pass
        return self._send(result)

    def _set_bom(self, data, api_key="", extract_pdfs=False):
        rows = upload_bom(data)
        s = self.server.app
        with s.lock:
            if s.busy:
                return self._send({'error':'Analysis currently running'},409)
            s.bom = rows
            s.agent_revision += 1
            # Exact MPN match (case-insensitive and whitespace-trimmed). Do not
            # use supplier-style loose matching to apply thermal safety limits.
            eligible = {r.mpn.strip().upper() for r in rows if r.mpn.strip()}
            s.verified = s.library.load_reviewed(eligible)
            s.library_matches = sorted(s.verified)
            s.results = {}
            s.extractions = {}
            s.pdf_requested = False
            # A library hit IS analysed component data: populate constraints and
            # the graph at upload time, without waiting for Supplier analysis.
            s.analysed = bool(s.verified)
            key=(api_key or os.environ.get('MOUSER_API_KEY','')).strip()
            s.busy=True
            s.agent_run={'status':'running','backend':'langgraph' if LANGGRAPH_AVAILABLE else 'stdlib_fallback',
                         'message':'Supplier and SQLite agents started automatically on BoM upload.'}
            s.progress = {'phase':'agents', 'done':0, 'total':len(eligible), 'percent':0, 'message':'Agent retrieval started'}
            n = len(s.library_matches)
            s.message = (f'Loaded {len(rows)} BoM lines. Automatically loaded and applied '
                         f'{n} previously reviewed MPN(s) from local SQLite. '
                         + ('Matching component constraints and graph updated. ' if n else '')
                         + 'Supplier and knowledge agents running automatically. '
                         'Unreviewed candidates do not affect the profile.')
        if not key:
            # No network work is possible: complete the two-agent graph now.
            # Load saved specifications before returning the first preview.
            result=run_workflow(rows,s.pcb,s.library,'',False,focus=s.agent_focus)
            with s.lock:
                s.busy=False
                s.agent_run={'status':'complete','backend':result['backend'],
                             'message':'SQLite retrieval complete. Enter a Supplier API key for automatic Mouser searches.'}
                s.progress={'phase':'complete','done':len(eligible),'total':len(eligible),
                            'percent':100,'message':'Offline agent evaluation complete'}
                s.agent_revision+=1
                s.message=(f'Loaded {len(rows)} BoM lines. Automatically loaded and applied '
                           f'{len(s.library_matches)} reviewed MPN(s) from SQLite. '
                           'Agent evaluated available data locally; no Mouser key configured.')
                decision=result['decision']
            try:record_decision(decision,s.pcb,[r.mpn for r in rows],result['backend'])
            except OSError:pass
            return self._send(s.snapshot())
        initial=s.snapshot()
        threading.Thread(target=self._background_agent_run, args=(rows,s.pcb,key,extract_pdfs),daemon=True).start()
        return self._send(initial)

    def _background_agent_run(self, bom, pcb, key, extract_pdfs):
        s=self.server.app
        total=len({r.mpn.strip().upper() for r in bom if r.mpn.strip()})
        count=0
        def tick(_):
            nonlocal count
            with s.lock:
                count+=1
                s.progress={'phase':'agents','done':count,'total':total,
                            'percent':min(95,round(95*count/max(1,total))),
                            'message':f'Supplier agent: {count}/{total} MPN(s) checked'}
        try:
            result=run_workflow(bom,pcb,s.library,key,extract_pdfs,on_progress=tick,focus=s.agent_focus)
            with s.lock:
                s.results=result.get('supplier_results',{})
                s.extractions=result.get('pdf_candidates',{})
                if s.extractions:
                    s.library.save_candidates(s.extractions,origin='supplier_pdf')
                # Re-read approved records. Network findings never alter approval.
                s.verified=s.library.load_reviewed({r.mpn.strip().upper() for r in bom if r.mpn.strip()})
                s.library_matches=sorted(s.verified)
                s.analysed=True
                s.pdf_requested=bool(extract_pdfs and key)
                s.agent_revision+=1
                decision=recommend(s.pcb,aggregate(s.bom,s.verified,s.pcb) if s.verified else None,
                                   preview_candidates(s.pcb,aggregate(s.bom,s.verified,s.pcb) if s.verified else None), s.bom, s.verified,focus=s.agent_focus)
                s.agent_run={'status':'complete','backend':result['backend'],
                     'message':'Automatic supplier and SQLite retrieval complete. Candidate PDF values require review.',
                     'conflicts':result.get('conflicts',[])}
                s.progress={'phase':'complete','done':total,'total':total,'percent':100,
                            'message':'Agent lookup complete'}
                s.busy=False
                s.message=f'Automatic {result["backend"]} workflow complete. {len(s.library_matches)} reviewed SQLite MPN(s) loaded; supplier documents shown as candidates.'
            try:record_decision(decision,pcb,[r.mpn for r in bom],result['backend'])
            except OSError:pass
        except Exception:
            with s.lock:
                s.busy=False
                s.agent_run={'status':'error','backend':'langgraph' if LANGGRAPH_AVAILABLE else 'stdlib_fallback',
                              'message':'Agent workflow failed; reviewed SQLite values remain available.'}
                s.progress={'phase':'error','done':count,'total':total,
                            'percent':min(99,round(100*count/max(1,total))),
                            'message':'Agent workflow failed'}
                s.message='Automatic retrieval failed. Approved SQLite data preserved; try Run analysis.'

    def _set_specs(self, data):
        s = self.server.app
        with s.lock:
            if s.busy:
                return self._send({'error':'Analysis currently running'},409)
            imported = upload_specifications(data, s.bom)
            s.library.save_reviewed(imported, origin='csv_import')
            # Read back the merged revisions (a partial update must not discard
            # parameters that were previously saved for the same alloy).
            s.verified.update(s.library.load_reviewed(imported))
            s.analysed = bool(s.verified)
            s.agent_revision+=1
            s.message = (f'Imported source-referenced specifications for {len(imported)} MPN(s) '
                         'and saved to the local library. Re-export MPN_reflow.csv to refresh the CSV. '
                         'Imported values are user-supplied, not independently verified.')
        return self._send(s.snapshot())

    def _review(self, data):
        s = self.server.app
        with s.lock:
            if s.busy:
                return self._send({'error': 'Analysis currently running'}, 409)
            if not s.bom:
                return self._send({'error': 'Upload a BoM first'}, 400)
            try:
                payload = json.loads(data)
            except (ValueError, UnicodeDecodeError):
                raise ValueError('Invalid review JSON') from None
            if not isinstance(payload, dict):
                raise ValueError('Review payload must be an object')
            reviewed = validate_reviews(payload.get('reviews'), s.bom)
            s.library.save_reviewed(reviewed, origin='manual_review')
            # Only currently ticked MPNs affect this BoM; their approved,
            # merged parameter sets come from SQLite, preserving old fields.
            # Unticking Apply disables a part for this session without deleting
            # its saved history, which is loaded again with a future BoM.
            s.verified = s.library.load_reviewed(reviewed)
            s.analysed = True
            s.agent_revision+=1
            s.message = (f'Applied reviewed values for {len(s.verified)} MPN(s). '
                         'Approved values saved to the local library. Export MPN_reflow.csv to '
                         'update the CSV snapshot. Agent weighting recalculated; graph remains illustrative.')
            snapshot=s.snapshot()
            try:record_decision(snapshot['agent_decision'],s.pcb,[r.mpn for r in s.bom],
                                s.agent_run.get('backend','stdlib_fallback'))
            except OSError:pass
        return self._send(snapshot)

    def _inspect_local_document(self, content):
        s = self.server.app
        query = parse_qs(urlsplit(self.path).query)
        mpn = (query.get('mpn') or [''])[0].strip().upper()
        name = (query.get('name') or ['document'])[0]
        with s.lock:
            if s.busy:
                return self._send({'error': 'Analysis currently running'}, 409)
            eligible = {r.mpn.strip().upper() for r in s.bom if r.mpn.strip()}
            if mpn not in eligible:
                return self._send({'error': 'MPN is not present in the BoM'}, 400)
        result = inspect_uploaded_document(mpn, content, name)
        with s.lock:
            s.extractions[mpn] = result
            s.library.save_candidates({mpn:result}, origin='local_document')
            s.message = (f'Inspected {name[:80]} for {mpn}. Candidate text is for manual review only. '
                         'Use Update profile to apply sourced figures.')
        return self._send(s.snapshot())

    def _set_pcb(self, obj):
        pcb = parse_pcb(obj)
        s = self.server.app
        with s.lock:
            if s.busy:
                return self._send({'error': 'Analysis currently running'}, 409)
            s.pcb = pcb
            s.agent_revision+=1
        return self._send(s.snapshot())

    def _pcb_file_action(self, path, data=b''):
        s = self.server.app
        with s.lock:
            if s.busy:
                return self._send({'error':'Analysis currently running'}, 409)
            if path.endswith('/save'):
                # Save the current GUI values as one atomic user action, so a
                # prior change event is not required to have finished first.
                if data:
                    try:
                        payload = json.loads(data)
                    except (ValueError, UnicodeDecodeError):
                        raise ValueError('Invalid PCB data') from None
                    if not isinstance(payload, dict):
                        raise ValueError('Invalid PCB data')
                    board = parse_pcb(payload.get('pcb', payload))
                else:
                    board = s.pcb  # backwards-compatible callers
                ident = save_pcb(board)
                s.pcb = board
                label = board.board_number or 'Default PCB'
                s.message = f'PCB {label} saved in data/pcb_profiles/ (ID: {ident}).'
            elif path.endswith('/load'):
                try:
                    payload = json.loads(data) if data else {}
                except (ValueError, UnicodeDecodeError):
                    raise ValueError('Invalid saved PCB selection') from None
                if not isinstance(payload, dict):
                    raise ValueError('Invalid saved PCB selection')
                ident = payload.get('id') or None
                s.pcb = load_pcb(ident)
                label = s.pcb.board_number or 'Default PCB'
                s.message = f'Loaded PCB {label} from Reflow_Profiler/data.'
            else:
                s.pcb = clear_pcb()
                s.message = 'Current PCB form reset. Your named saved PCBs remain in data/pcb_profiles/.'
            s.agent_revision+=1
        return self._send(s.snapshot())

    def _analyse(self, obj):
        s = self.server.app
        api_key = str(obj.get('api_key') or '').strip() or os.environ.get('MOUSER_API_KEY', '').strip()
        run_pdf = bool(obj.get('extract_pdfs')) and bool(api_key)
        with s.lock:
            if not s.bom:
                return self._send({'error': 'Upload a BoM first'}, 400)
            if s.busy:
                return self._send({'error': 'Another analysis is running'}, 409)
            s.busy = True
            bom = list(s.bom)
            eligible = list(dict.fromkeys(r.mpn.strip().upper() for r in bom if r.mpn.strip()
                           and r.mpn.strip().casefold() not in ('na','n/a','tbd','unknown','-')))
            total = max(1, len(eligible) * (2 if run_pdf else 1))
            s.progress = {'phase':'supplier', 'done':0, 'total':total, 'percent':0,
                          'message':f'Supplier lookup: 0/{len(eligible)} MPNs'}

        count = 0
        def on_supplier(mpn):
            nonlocal count
            with s.lock:
                count += 1
                s.progress = {'phase':'supplier', 'done':count, 'total':total,
                              'percent':min(99,round(count/total*100)),
                              'message':f'Supplier lookup: {count}/{len(eligible)} MPNs'}

        def on_pdf(mpn):
            nonlocal count
            with s.lock:
                count += 1
                s.progress = {'phase':'datasheets', 'done':count, 'total':total,
                              'percent':min(99,round(count/total*100)),
                              'message':f'Datasheet checks: {count-len(eligible)}/{len(eligible)} MPNs'}
        try:
            results = lookup_components(bom, api_key, on_progress=on_supplier)
            if run_pdf:
                with s.lock:
                    s.progress['phase'] = 'datasheets'
                    s.progress['message'] = f'Datasheet checks: 0/{len(eligible)} MPNs'
            extractions = extract_component_reflow(results, on_progress=on_pdf) if run_pdf else {}
            if extractions:
                s.library.save_candidates(extractions, origin='supplier_pdf')
            with s.lock:
                s.results = results
                s.extractions = extractions
                s.pdf_requested = run_pdf
                s.analysed = True
                s.agent_revision+=1
                source_count = sum(bool(v.get('spec')) for v in s.verified.values())
                if api_key:
                    unique = len(results)
                    matched = sum(v.get('status') == 'matched' for v in results.values())
                    failed = sum(v.get('status') == 'error' for v in results.values())
                    candidates = sum(v.get('status') == 'candidate_review' for v in results.values())
                    s.message = (f'Supplier search: {matched}/{unique} exact MPN matches, {candidates} possible variants, {failed} API/connection errors. '
                                 f'{source_count} MPN(s) have manually imported, source-referenced reflow limits. '
                                 + ('PDF candidates extracted for manual review. ' if run_pdf and pdf_support() else '')
                                 + ('Install optional pypdf to read PDF datasheets. ' if run_pdf and not pdf_support() else '')
                                 + 'Unreviewed extracted values are excluded from aggregation.')
                else:
                    s.message = (f'Offline analysis: no Supplier API key supplied. Enter a key in the GUI '
                                 f'or configure MOUSER_API_KEY locally. {source_count} MPN(s) have '
                                 'source-referenced reflow limits; missing values remain N/A.')
                fallback_count = sum(bool(v.get('alldatasheet_url')) and not v.get('datasheet_url')
                                     for v in results.values())
                if fallback_count:
                    s.message += (f' AllDatasheet lookup links available for {fallback_count} MPN(s) '
                                  '(manual browser review; no confirmed PDF or extracted data).')
                s.progress = {'phase':'complete', 'done':total, 'total':total, 'percent':100,
                              'message':f'Analysis complete: {len(eligible)} MPNs checked'}
                s.busy = False
            return self._send(s.snapshot())

        finally:
            with s.lock:
                if s.progress.get('phase') != 'complete':
                    s.progress['phase'] = 'error'
                    s.progress['message'] = 'Analysis stopped before completion'
                s.busy = False
