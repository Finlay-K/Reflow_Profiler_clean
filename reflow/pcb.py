"""PCB properties and input validation."""
from __future__ import annotations
from dataclasses import dataclass, asdict
import math

ALLOYS = ('SAC305 (lead-free)', 'Sn63/Pb37', 'Other / unspecified')
COPPER_WEIGHTS = (0.5, 1.0, 2.0, 3.0)
MATERIALS = ('FR-4', 'High-Tg FR-4', 'Polyimide', 'Rogers (RF)', 'Aluminium-core', 'Other', '')
FINISHES = ('ENIG', 'HASL (Leaded)', 'HASL (Lead-free)', 'OSP', 'Immersion Silver', 'Immersion Tin', '')

@dataclass(frozen=True)
class PCBAttributes:
    thickness_mm: float = 1.6
    copper_oz: float = 1.0
    layer_count: int = 4
    solder_alloy: str = ALLOYS[0]
    board_number: str = ''
    length_mm: float | None = None
    width_mm: float | None = None
    material: str = ''
    finish: str = ''
    tg_c: float | None = None
    notes: str = ''

    def json(self) -> dict:
        return asdict(self)


def _optional_dimension(data: dict, name: str, low: float, high: float) -> float | None:
    raw = data.get(name)
    if raw is None or raw == '':
        return None
    try:
        value = float(raw)
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError(f'{name} must be a number') from exc
    if not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f'{name} must be between {low} and {high}')
    return value


def parse_pcb(data: dict) -> PCBAttributes:
    if not isinstance(data, dict):
        raise ValueError('PCB configuration must be an object')
    thickness = _optional_dimension(data, 'thickness_mm', 0.2, 6.0)
    copper = _optional_dimension(data, 'copper_oz', 0.5, 3.0)
    try:
        layers = float(data.get('layer_count', 4))
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError('Layer count must be an integer') from exc
    thickness = 1.6 if thickness is None else thickness
    copper = 1.0 if copper is None else copper
    if copper not in COPPER_WEIGHTS:
        raise ValueError('Copper weight must be 0.5, 1, 2 or 3 oz/ft²')
    if not math.isfinite(layers) or not layers.is_integer() or not 1 <= layers <= 40:
        raise ValueError('Layer count must be a whole number from 1 to 40')
    alloy = str(data.get('solder_alloy', ALLOYS[0]))
    material = str(data.get('material') or '')
    finish = str(data.get('finish') or '')
    if alloy not in ALLOYS or material not in MATERIALS or finish not in FINISHES:
        raise ValueError('Unknown solder alloy, PCB material or finish')
    board_number = str(data.get('board_number') or '').strip()[:120]
    notes = str(data.get('notes') or '').strip()[:4000]
    return PCBAttributes(
        thickness_mm=thickness, copper_oz=copper, layer_count=int(layers), solder_alloy=alloy,
        board_number=board_number,
        length_mm=_optional_dimension(data, 'length_mm', 1, 2000),
        width_mm=_optional_dimension(data, 'width_mm', 1, 2000),
        material=material, finish=finish, tg_c=_optional_dimension(data, 'tg_c', 50, 400), notes=notes)
