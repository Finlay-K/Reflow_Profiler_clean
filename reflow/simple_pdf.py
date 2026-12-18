"""PDF drawing and text operations used by the profile report."""
from __future__ import annotations

import re
import zlib
from datetime import datetime, timezone
from io import BytesIO
from math import pi

A4 = (595.2755905511812, 841.8897637795277)

# Common Adobe Helvetica advance widths in 1/1000 em. Unknown glyphs use a
# conservative fallback. The real viewer lays out text using built-in fonts.
_WIDTHS = {
    ' ': 278, '!':278, '"':355, '#':556, '$':556, '%':889, '&':667,
    "'":191, '(':333, ')':333, '*':389, '+':584, ',':278, '-':333,
    '.':278, '/':278, ':':278, ';':278, '<':584, '=':584, '>':584,
    '?':556, '@':1015, '[':278, '\\':278, ']':278, '^':469, '_':556,
    '`':333, '{':334, '|':260, '}':334, '~':584,
    'A':667, 'B':667, 'C':722, 'D':722, 'E':667, 'F':611, 'G':778,
    'H':722, 'I':278, 'J':500, 'K':667, 'L':556, 'M':833, 'N':722,
    'O':778, 'P':667, 'Q':778, 'R':722, 'S':667, 'T':611, 'U':722,
    'V':667, 'W':944, 'X':667, 'Y':667, 'Z':611,
    'a':556, 'b':556, 'c':500, 'd':556, 'e':556, 'f':278, 'g':556,
    'h':556, 'i':222, 'j':222, 'k':500, 'l':222, 'm':833, 'n':556,
    'o':556, 'p':556, 'q':556, 'r':333, 's':500, 't':278, 'u':556,
    'v':500, 'w':722, 'x':500, 'y':500, 'z':500,
    '0':556, '1':556, '2':556, '3':556, '4':556, '5':556,
    '6':556, '7':556, '8':556, '9':556,
    '°':400, '–':556, '—':1000, '²':333, 'µ':556,
}


def stringWidth(text: str, font: str, size: float) -> float:
    """Approximate Helvetica layout, sufficient for truncating report cells."""
    factor = 1.035 if font.endswith('-Bold') else 1.0
    return sum(_WIDTHS.get(ch, 550) for ch in str(text)) * float(size) * factor / 1000


def HexColor(s: str) -> tuple[float, float, float]:
    s = str(s).strip().lstrip('#')
    if not re.fullmatch(r'[0-9a-fA-F]{6}', s):
        raise ValueError('Invalid report colour')
    return tuple(int(s[i:i+2], 16) / 255 for i in (0,2,4))


def _num(v) -> str:
    return f'{float(v):.4f}'.rstrip('0').rstrip('.') or '0'


def _encoded(text) -> bytes:
    value = str(text).replace('\r', ' ').replace('\n', ' ')
    b = value.encode('cp1252', errors='replace')
    return b.replace(b'\\',b'\\\\').replace(b'(',b'\\(').replace(b')',b'\\)')


class _Path:
    def __init__(self):
        self.commands = []

    def moveTo(self, x, y):
        self.commands.append(f'{_num(x)} {_num(y)} m')

    def lineTo(self, x, y):
        self.commands.append(f'{_num(x)} {_num(y)} l')


class Canvas:
    def __init__(self, output: BytesIO, pagesize=A4, pageCompression=1):
        self.output = output
        self.pagesize = pagesize
        self.compress = bool(pageCompression)
        self.font = 'Helvetica'
        self.fontsize = 9
        self.operations = []
        self.title = 'Reflow Profile Breakdown'
        self.author = 'Reflow Profiler'
        self._page_done = False

    def _write(self, command):
        if isinstance(command, str):
            command = command.encode('ascii')
        self.operations.append(command + b'\n')

    def setTitle(self, title): self.title = str(title)
    def setAuthor(self, author): self.author = str(author)

    def setFillColor(self, rgb):
        self._write(' '.join(_num(x) for x in rgb) + ' rg')

    def setStrokeColor(self, rgb):
        self._write(' '.join(_num(x) for x in rgb) + ' RG')

    def setLineWidth(self, width): self._write(f'{_num(width)} w')

    def setFont(self, name, size):
        if name not in ('Helvetica', 'Helvetica-Bold'):
            raise ValueError('Only Helvetica or Helvetica-Bold is available')
        self.font, self.fontsize = name, float(size)

    def setDash(self, on=None, off=None):
        if on is None:
            self._write('[] 0 d')
        else:
            self._write(f'[{_num(on)} {_num(on if off is None else off)}] 0 d')

    def rect(self, x, y, w, h, stroke=1, fill=0):
        self._write(f'{_num(x)} {_num(y)} {_num(w)} {_num(h)} re {self._op(stroke,fill)}')

    @staticmethod
    def _op(stroke, fill):
        return 'B' if stroke and fill else 'S' if stroke else 'f' if fill else 'n'

    def roundRect(self, x, y, w, h, r, stroke=1, fill=0):
        r = max(0, min(float(r),float(w)/2,float(h)/2))
        k = 0.5522847498307936 * r
        commands = [
            f'{_num(x+r)} {_num(y)} m', f'{_num(x+w-r)} {_num(y)} l',
            f'{_num(x+w-r+k)} {_num(y)} {_num(x+w)} {_num(y+r-k)} {_num(x+w)} {_num(y+r)} c',
            f'{_num(x+w)} {_num(y+h-r)} l',
            f'{_num(x+w)} {_num(y+h-r+k)} {_num(x+w-r+k)} {_num(y+h)} {_num(x+w-r)} {_num(y+h)} c',
            f'{_num(x+r)} {_num(y+h)} l',
            f'{_num(x+r-k)} {_num(y+h)} {_num(x)} {_num(y+h-r+k)} {_num(x)} {_num(y+h-r)} c',
            f'{_num(x)} {_num(y+r)} l',
            f'{_num(x)} {_num(y+r-k)} {_num(x+r-k)} {_num(y)} {_num(x+r)} {_num(y)} c',
            'h', self._op(stroke,fill)
        ]
        for cmd in commands:self._write(cmd)

    def circle(self, x, y, r, stroke=1, fill=0):
        k = 0.5522847498307936 * r
        self._write(f'{_num(x+r)} {_num(y)} m')
        for s in (
            (x+r,y+k,x+k,y+r,x,y+r),
            (x-k,y+r,x-r,y+k,x-r,y),
            (x-r,y-k,x-k,y-r,x,y-r),
            (x+k,y-r,x+r,y-k,x+r,y)):
            self._write(' '.join(_num(v) for v in s) + ' c')
        self._write('h')
        self._write(self._op(stroke,fill))

    def line(self,x1,y1,x2,y2):
        self._write(f'{_num(x1)} {_num(y1)} m {_num(x2)} {_num(y2)} l S')

    def _text(self, x, y, text):
        f = 'F2' if self.font == 'Helvetica-Bold' else 'F1'
        header=f'BT /{f} {_num(self.fontsize)} Tf 1 0 0 1 {_num(x)} {_num(y)} Tm ('.encode('ascii')
        self._write(header+_encoded(text)+b') Tj ET')

    def drawString(self,x,y,text): self._text(x,y,text)
    def drawRightString(self,x,y,text):
        self._text(x-stringWidth(text,self.font,self.fontsize),y,text)
    def drawCentredString(self,x,y,text):
        self._text(x-stringWidth(text,self.font,self.fontsize)/2,y,text)

    def beginPath(self):return _Path()
    def drawPath(self,path,stroke=1,fill=0):
        for command in path.commands: self._write(command)
        self._write(self._op(stroke,fill))

    def showPage(self): self._page_done = True

    def save(self):
        stream = b''.join(self.operations)
        if self.compress:
            stream = zlib.compress(stream)
        content_dict=f'<< /Length {len(stream)}'+(' /Filter /FlateDecode' if self.compress else '')+' >>\n'
        objects = [
            b'<< /Type /Catalog /Pages 2 0 R >>',
            b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
            (f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {_num(self.pagesize[0])} {_num(self.pagesize[1])}] '
              '/Resources << /Font << /F1 4 0 R /F2 5 0 R >> >> /Contents 6 0 R >>').encode('ascii'),
            b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>',
            b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>',
            content_dict.encode('ascii')+b'stream\n'+stream+b'\nendstream',
            (b'<< /Title ('+_encoded(self.title)+b') /Author ('+_encoded(self.author)+b') '
             +b'/Producer (Reflow Profiler) >>'),
        ]
        result=bytearray(b'%PDF-1.4\n%\xe2\xe3\xcf\xd3\n')
        offsets=[0]
        for i,obj in enumerate(objects,1):
            offsets.append(len(result))
            result.extend(f'{i} 0 obj\n'.encode('ascii')+obj+b'\nendobj\n')
        start=len(result)
        result.extend(f'xref\n0 {len(objects)+1}\n0000000000 65535 f \n'.encode('ascii'))
        for offset in offsets[1:]:
            result.extend(f'{offset:010d} 00000 n \n'.encode('ascii'))
        result.extend(f'trailer\n<< /Size {len(objects)+1} /Root 1 0 R /Info 7 0 R >>\nstartxref\n{start}\n%%EOF\n'.encode('ascii'))
        self.output.write(result)
