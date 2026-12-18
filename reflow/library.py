"""Local persistent reflow component library.

SQLite retains complete revision history. MPN_reflow.csv is a replaceable snapshot.
Supplier/PDF values are candidates only until approved by a user.
"""
from __future__ import annotations
import csv
import json
import os
import sqlite3
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from .specs import HEADERS, RANGES

BASE = Path(__file__).resolve().parent.parent
CSV_FIELDS = (
    'MPN', 'Status', 'Alloy', 'Source reference', 'Reviewed UTC', 'Approved revision',
    'Parameter source details (JSON)',
    HEADERS['preheatTemp'], HEADERS['preheatTime'], HEADERS['ramp'], *RANGES['soakTemp'], *RANGES['soakTime'],
    *RANGES['tal'], HEADERS['peak'], HEADERS['cooling'], HEADERS['nearPeak'],
    'Candidate JSON (unverified)', 'Candidate source', 'Candidate detected UTC',
    'Candidate revision',
)


def data_dir() -> Path:
    return Path(os.environ.get('REFLOW_DATA_DIR') or (BASE / 'data')).resolve()


def utc_stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def _mpn(mpn) -> str:
    result = str(mpn or '').strip().upper()
    if not result or len(result) > 200 or any(c in result for c in '\r\n\x00'):
        raise ValueError('Invalid MPN for component library')
    return result


def _json(value: dict) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def _safe_csv(value) -> str:
    """Prevent spreadsheet formula injection in exported text fields."""
    txt = str(value if value is not None else '')
    if txt.lstrip().startswith(('=', '+', '-', '@')):
        return "'" + txt
    return txt


class ReflowStore:
    def __init__(self, folder: Path | None = None):
        self.folder = Path(folder).resolve() if folder is not None else data_dir()
        self.folder.mkdir(parents=True, exist_ok=True)
        self.db_path = self.folder / 'MPN_reflow.sqlite3'
        self.csv_path = self.folder / 'MPN_reflow.csv'
        with self._db() as db:
            db.executescript("""
              CREATE TABLE IF NOT EXISTS approved_specs (
                  mpn TEXT PRIMARY KEY, spec_json TEXT NOT NULL, source TEXT NOT NULL,
                  alloy TEXT NOT NULL, origin TEXT NOT NULL, updated_utc TEXT NOT NULL,
                  revision INTEGER NOT NULL, field_sources_json TEXT NOT NULL DEFAULT '{}');
              CREATE TABLE IF NOT EXISTS candidate_specs (
                  mpn TEXT PRIMARY KEY, spec_json TEXT NOT NULL, source TEXT NOT NULL,
                  origin TEXT NOT NULL, updated_utc TEXT NOT NULL,
                  revision INTEGER NOT NULL);
              CREATE TABLE IF NOT EXISTS record_history (
                  id INTEGER PRIMARY KEY AUTOINCREMENT, mpn TEXT NOT NULL,
                  kind TEXT NOT NULL CHECK (kind IN ('reviewed','candidate')),
                  spec_json TEXT NOT NULL, source TEXT NOT NULL, alloy TEXT NOT NULL,
                  origin TEXT NOT NULL, recorded_utc TEXT NOT NULL,
                  revision INTEGER NOT NULL, field_sources_json TEXT NOT NULL DEFAULT '{}',
                  UNIQUE (mpn,kind,revision));
              CREATE INDEX IF NOT EXISTS idx_history_mpn ON record_history(mpn);
            """)
            # Migrate existing databases in place.
            for table in ('approved_specs', 'record_history'):
                columns = {r['name'] for r in db.execute(f'PRAGMA table_info({table})')}
                if 'field_sources_json' not in columns:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN field_sources_json TEXT NOT NULL DEFAULT '{{}}'")
        if not self.csv_path.exists():
            self.export_csv()

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.db_path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def _upsert(self, db, kind: str, mpn: str, spec: dict,
                source: str, alloy: str, origin: str) -> bool:
        table = 'approved_specs' if kind == 'reviewed' else 'candidate_specs'
        old = db.execute(f'SELECT * FROM {table} WHERE mpn=?', (mpn,)).fetchone()
        stamp = utc_stamp()
        field_sources = {}
        if kind == 'reviewed':
            # Preserve earlier fields when a new CSV/document provides only some
            # of the parameters. Never merge across different solder alloys.
            prior = json.loads(old['spec_json']) if old and old['alloy'] == alloy else {}
            field_sources = json.loads(old['field_sources_json']) if old and old['alloy'] == alloy else {}
            merged = dict(prior)
            for field, value in spec.items():
                if field not in prior or prior[field] != value:
                    field_sources[field] = {'source': source, 'origin': origin, 'updated_utc': stamp}
                merged[field] = value
            spec = merged
        serialized = _json(spec)
        if old and old['spec_json'] == serialized and old['source'] == source \
                and old['origin'] == origin and (kind != 'reviewed' or old['alloy'] == alloy):
            return False
        revision = int(old['revision']) + 1 if old else 1
        if kind == 'reviewed':
            db.execute('''INSERT INTO approved_specs
                (mpn,spec_json,source,alloy,origin,updated_utc,revision,field_sources_json)
                VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(mpn) DO UPDATE SET
                spec_json=excluded.spec_json,source=excluded.source,
                alloy=excluded.alloy,origin=excluded.origin,
                updated_utc=excluded.updated_utc,revision=excluded.revision,
                field_sources_json=excluded.field_sources_json''',
                (mpn,serialized,source,alloy,origin,stamp,revision,_json(field_sources)))
        else:
            db.execute('''INSERT INTO candidate_specs
                (mpn,spec_json,source,origin,updated_utc,revision)
                VALUES(?,?,?,?,?,?) ON CONFLICT(mpn) DO UPDATE SET
                spec_json=excluded.spec_json,source=excluded.source,
                origin=excluded.origin,updated_utc=excluded.updated_utc,
                revision=excluded.revision''',
                (mpn,serialized,source,origin,stamp,revision))
        db.execute('''INSERT INTO record_history
            (mpn,kind,spec_json,source,alloy,origin,recorded_utc,revision,field_sources_json)
            VALUES(?,?,?,?,?,?,?,?,?)''',
            (mpn,kind,serialized,source,alloy,origin,stamp,revision,_json(field_sources)))
        return True

    def save_reviewed(self, records: dict, *, origin: str = 'manual_review') -> int:
        """Save reviewed/imported records, keeping previous revisions and other MPNs."""
        changed = 0
        with self._db() as db:
            for key, record in records.items():
                mpn = _mpn(key)
                spec = record.get('spec') or {}
                source = str(record.get('source') or '').strip()
                if not spec or not source:
                    continue
                alloy = str(record.get('alloy') or 'any').lower()
                if alloy not in ('any', 'lead-free', 'leaded'):
                    raise ValueError(f'{mpn}: unsupported solder applicability')
                changed += self._upsert(db,'reviewed',mpn,spec,source,alloy,origin)
        return changed

    def save_candidates(self, extractions: dict, *, origin: str = 'supplier_pdf') -> int:
        """Save extracted text without making it an approved thermal constraint."""
        changed = 0
        with self._db() as db:
            for key, record in extractions.items():
                mpn = _mpn(key)
                raw = record.get('reflow') or {}
                if not isinstance(raw, dict):
                    continue
                meaningful = {k: str(v) for k,v in raw.items()
                              if v is not None and str(v).strip().upper() not in ('','NA','N/A','NONE')}
                if not meaningful:
                    continue
                source = str(record.get('source_url') or record.get('local_document') or '').strip()
                changed += self._upsert(db,'candidate',mpn,meaningful,source,'',origin)
        return changed

    def load_reviewed(self, mpns) -> dict:
        eligible = {_mpn(k) for k in mpns if str(k).strip()}
        if not eligible:
            return {}
        with self._db() as db:
            data = db.execute('SELECT * FROM approved_specs').fetchall()
        return {r['mpn']: {'spec':json.loads(r['spec_json']),
                'source':r['source'],'alloy':r['alloy'],'reviewed':True}
                for r in data if r['mpn'] in eligible}

    def stats(self) -> dict:
        with self._db() as db:
            reviewed = db.execute('SELECT COUNT(*) FROM approved_specs').fetchone()[0]
            candidate = db.execute('SELECT COUNT(*) FROM candidate_specs').fetchone()[0]
            total = db.execute('SELECT COUNT(*) FROM (SELECT mpn FROM approved_specs UNION SELECT mpn FROM candidate_specs)').fetchone()[0]
            revisions = db.execute('SELECT COUNT(*) FROM record_history').fetchone()[0]
        return {'mpns':total,'reviewed':reviewed,'candidate':candidate,
                'revisions':revisions,'csv_path':str(self.csv_path)}

    def export_csv(self) -> dict:
        """Rebuild the full CSV from DB, replacing atomically to avoid partial writes."""
        with self._db() as db:
            approved = {r['mpn']:r for r in db.execute('SELECT * FROM approved_specs')}
            candidates = {r['mpn']:r for r in db.execute('SELECT * FROM candidate_specs')}
        keys = sorted(set(approved)|set(candidates))
        fd,temp=tempfile.mkstemp(prefix='.MPN_reflow_',suffix='.tmp',dir=self.folder)
        try:
            with os.fdopen(fd,'w',newline='',encoding='utf-8-sig') as fp:
                writer=csv.DictWriter(fp,fieldnames=CSV_FIELDS,lineterminator='\r\n')
                writer.writeheader()
                for mpn in keys:
                    a,c=approved.get(mpn),candidates.get(mpn)
                    rec={header:'' for header in CSV_FIELDS}
                    rec['MPN']=mpn
                    rec['Status']=('Reviewed' if a and a['origin']=='manual_review'
                                   else 'Source-referenced CSV import' if a
                                   else 'Extracted - NOT VERIFIED')
                    if a:
                        spec=json.loads(a['spec_json'])
                        rec.update({'Alloy':a['alloy'],'Source reference':a['source'],
                                    'Reviewed UTC':a['updated_utc'],'Approved revision':a['revision'],
                                    'Parameter source details (JSON)':a['field_sources_json']})
                        for key,header in HEADERS.items():
                            rec[header]=spec.get(key,'')
                        for key,headers in RANGES.items():
                            if key in spec:
                                rec[headers[0]],rec[headers[1]]=spec[key]
                    if c:
                        rec['Candidate JSON (unverified)']=c['spec_json']
                        rec['Candidate source']=c['source']
                        rec['Candidate detected UTC']=c['updated_utc']
                        rec['Candidate revision']=c['revision']
                    writer.writerow({header:_safe_csv(rec[header]) for header in CSV_FIELDS})
                fp.flush()
                os.fsync(fp.fileno())
            try:
                os.replace(temp,self.csv_path)
            except PermissionError as exc:
                raise ValueError('Cannot update MPN_reflow.csv while it is open in Excel. Close the CSV and try again.') from exc
        finally:
            if os.path.exists(temp):os.unlink(temp)
        return {'mpns':len(keys),'path':str(self.csv_path),'filename':self.csv_path.name}
