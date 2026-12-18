"""Read BoMs from delimited text or the first sheet of an Excel workbook."""
from __future__ import annotations
import csv
import io
from dataclasses import dataclass, asdict

MAX_BOM_ROWS = 5000
COLUMNS = ('item', 'stock', 'description', 'qty', 'ref', 'notes', 'mpn')
ALIASES = {
    'item': ('item', 'item number'),
    'stock': ('stock', 'stock code'),
    'description': ('description', 'part description'),
    'qty': ('qty', 'quantity'),
    'ref': ('ref', 'reference', 'references', 'designators'),
    'notes': ('notes', 'note', 'remarks', 'comments'),
    'mpn': ('mpn', 'manufacturer part number', 'manufacturer part no', 'manufacturers part number'),
}

@dataclass(frozen=True)
class BomRow:
    item: str
    stock: str
    description: str
    qty: str
    ref: str
    notes: str
    mpn: str

    def json(self) -> dict[str, str]:
        return asdict(self)


def decode_upload(data: bytes) -> str:
    # Excel exports from Windows may be UTF-8 with BOM or legacy CP1252.
    for enc in ('utf-8-sig', 'cp1252'):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ValueError('File could not be decoded')


def parse_table(data: bytes | str) -> list[list[str]]:
    text = decode_upload(data) if isinstance(data, bytes) else data.lstrip('\ufeff')
    if not text.strip():
        raise ValueError('The file is empty')
    # Handle common Excel semicolon-separated exports and tab-separated text.
    first = next((line for line in text.splitlines() if line.strip()), '')
    delimiter = max((',', ';', '\t'), key=lambda sep: first.count(sep))
    return [list(row) for row in csv.reader(io.StringIO(text, newline=''), delimiter=delimiter)
            if any(cell.strip() for cell in row)]


def parse_bom(data: bytes | str) -> list[BomRow]:
    table = parse_table(data)
    if len(table) < 2:
        raise ValueError('BoM requires a header row and at least one item')
    header = [h.strip().casefold() for h in table[0]]
    indexes: dict[str, int] = {}
    for key, accepted in ALIASES.items():
        indexes[key] = next((i for i, h in enumerate(header) if h in accepted), -1)
    if indexes['mpn'] < 0:
        raise ValueError('Missing MPN header. Expected Item, Stock, Description, Qty, Ref, Notes, MPN')
    if len(table) - 1 > MAX_BOM_ROWS:
        raise ValueError(f'Maximum supported BoM size is {MAX_BOM_ROWS} rows')
    result = []
    for number, raw in enumerate(table[1:], start=1):
        values = {k: (raw[i].strip() if 0 <= i < len(raw) else '') for k, i in indexes.items()}
        values['item'] = values['item'] or str(number)
        result.append(BomRow(**values))
    return result

# Read SpreadsheetML directly without running workbook macros.
def parse_excel(data: bytes) -> list[BomRow]:
    from zipfile import ZipFile, BadZipFile
    from xml.etree import ElementTree as ET
    from posixpath import normpath, dirname
    NS = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
    REL = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
    PACKAGE = '{http://schemas.openxmlformats.org/package/2006/relationships}'
    try:
        with ZipFile(io.BytesIO(data)) as book:
            if sum(i.file_size for i in book.infolist()) > 40_000_000:
                raise ValueError('Excel workbook expands beyond the supported 40 MB limit')
            names = set(book.namelist())
            shared = []
            if 'xl/sharedStrings.xml' in names:
                content = book.read('xl/sharedStrings.xml')
                root = ET.fromstring(content)
                shared = [''.join(e.text or '' for e in si.iter(NS + 't')) for si in root.findall(NS + 'si')]
            workbook = ET.fromstring(book.read('xl/workbook.xml'))
            first_sheet = workbook.find(f'{NS}sheets/{NS}sheet')
            if first_sheet is None:
                raise ValueError('Excel workbook has no worksheets')
            rid = first_sheet.get(REL + 'id')
            path = 'xl/worksheets/sheet1.xml'
            if 'xl/_rels/workbook.xml.rels' in names:
                rels = ET.fromstring(book.read('xl/_rels/workbook.xml.rels'))
                for r in rels.findall(PACKAGE + 'Relationship'):
                    if r.get('Id') == rid:
                        target = r.get('Target', '')
                        path = target.lstrip('/') if target.startswith('/') else normpath('xl/' + target)
                        break
            if path not in names:
                raise ValueError('Could not find the Excel worksheet data')
            if book.getinfo(path).file_size > 20_000_000:
                raise ValueError('Excel worksheet is too large')
            sheet = ET.fromstring(book.read(path))
            table: list[list[str]] = []
            for row in sheet.iter(NS + 'row'):
                result: list[str] = []
                for c in row.findall(NS + 'c'):
                    address = c.get('r') or ''
                    letters = ''.join(v for v in address if v.isalpha())
                    col = 0
                    for letter in letters.upper():
                        col = col*26 + ord(letter)-64
                    col = col - 1 if letters else len(result)
                    if col < 0 or col > 200:
                        continue
                    if c.get('t') == 'inlineStr':
                        item = ''.join(node.text or '' for node in c.iter(NS + 't'))
                    else:
                        v = c.find(NS + 'v')
                        item = v.text if v is not None and v.text is not None else ''
                        if c.get('t') == 's' and item:
                            idx = int(item)
                            item = shared[idx]
                    if len(result) <= col:
                        result.extend(['']*(col-len(result)+1))
                    result[col] = str(item)
                if any(cell.strip() for cell in result):
                    table.append(result)
                if len(table) > MAX_BOM_ROWS + 1:
                    raise ValueError(f'Maximum supported BoM size is {MAX_BOM_ROWS} rows')
    except (BadZipFile, KeyError, ET.ParseError, IndexError) as exc:
        raise ValueError('Invalid or unsupported Excel workbook') from exc
    return rows_to_bom(table)


def rows_to_bom(table: list[list[str]]) -> list[BomRow]:
    if len(table) < 2:
        raise ValueError('BoM requires a header and at least one item')
    header = [h.strip().casefold() for h in table[0]]
    indexes = {key: next((i for i, h in enumerate(header) if h in options), -1)
               for key, options in ALIASES.items()}
    if indexes['mpn'] < 0:
        raise ValueError('Missing MPN header. Expected Item, Stock, Description, Qty, Ref, Notes, MPN')
    if len(table) - 1 > MAX_BOM_ROWS:
        raise ValueError('Too many BoM rows')
    return [BomRow(**{**{k:(raw[i].strip() if 0 <= i < len(raw) else '') for k,i in indexes.items()},
                       'item':(raw[indexes['item']].strip() if 0 <= indexes['item'] < len(raw) else '') or str(n)})
            for n,raw in enumerate(table[1:],1)]


_original_parse_bom = parse_bom

def parse_bom(data: bytes | str) -> list[BomRow]:
    if isinstance(data, bytes) and data[:4] == b'PK\x03\x04':
        return parse_excel(data)
    return _original_parse_bom(data)
