"""Append each recommendation and its board context to the local decision log."""
from __future__ import annotations
import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from ..library import data_dir
_LOCK=threading.Lock()

def record_decision(decision,pcb,mpns,backend):
    payload={'recorded_utc':datetime.now(timezone.utc).isoformat(timespec='seconds'),
             'board_number':pcb.board_number,'pcb':pcb.json(),
             'mpn_count':len(set(mpns)), 'backend':backend,
             'decision':decision}
    path=data_dir()/'agent_decisions.jsonl'
    with _LOCK:
        with path.open('a',encoding='utf-8') as file:
            file.write(json.dumps(payload,ensure_ascii=False,allow_nan=False)+'\n')
    return str(path)
