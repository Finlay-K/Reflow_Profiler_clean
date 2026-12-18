"""Save named PCB configurations and the most recently opened board."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from .pcb import parse_pcb, PCBAttributes

STORE_FILE = Path(__file__).resolve().parent.parent / 'data' / 'pcb.json'


def _profile_dir() -> Path:
    return STORE_FILE.parent / 'pcb_profiles'


def _profile_id(board_number: str) -> str:
    name = board_number.strip() or 'Default PCB'
    slug = re.sub(r'[^a-z0-9]+', '_', name.lower()).strip('_')[:55] or 'board'
    digest = hashlib.sha256(name.casefold().encode('utf-8')).hexdigest()[:10]
    return f'{slug}_{digest}'


def _write_json(path: Path, pcb: PCBAttributes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(pcb.json(), ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)


def save_pcb(pcb: PCBAttributes) -> str:
    """Persist a board by its board number; update last-used legacy file."""
    identifier = _profile_id(pcb.board_number)
    _write_json(_profile_dir() / f'{identifier}.json', pcb)
    _write_json(STORE_FILE, pcb)
    return identifier


def list_saved_pcbs() -> list[dict]:
    """List valid local PCB profiles without exposing arbitrary filesystem paths."""
    result = []
    for path in sorted(_profile_dir().glob('*.json')):
        try:
            pcb = parse_pcb(json.loads(path.read_text(encoding='utf-8')))
            # Verify that a file really belongs to the claimed board number.
            if path.stem != _profile_id(pcb.board_number):
                continue
            result.append({'id': path.stem, 'board_number': pcb.board_number or 'Default PCB',
                           'thickness_mm': pcb.thickness_mm, 'layer_count': pcb.layer_count})
        except (ValueError, TypeError, OSError, json.JSONDecodeError):
            # A damaged individual record should not prevent loading others.
            continue
    return sorted(result, key=lambda item: item['board_number'].casefold())


def load_pcb(profile_id: str | None = None) -> PCBAttributes:
    """Load a named profile or the last-used PCB (legacy behaviour)."""
    if profile_id is None:
        if not STORE_FILE.exists():
            return PCBAttributes()
        return parse_pcb(json.loads(STORE_FILE.read_text(encoding='utf-8')))
    if not isinstance(profile_id, str) or profile_id not in {p['id'] for p in list_saved_pcbs()}:
        raise ValueError('Saved PCB not found; choose a saved board from the list')
    pcb = parse_pcb(json.loads((_profile_dir() / f'{profile_id}.json').read_text(encoding='utf-8')))
    _write_json(STORE_FILE, pcb)
    return pcb


def clear_pcb() -> PCBAttributes:
    """Reset the current form, preserving all named saved boards."""
    if STORE_FILE.exists():
        STORE_FILE.unlink()
    return PCBAttributes()
