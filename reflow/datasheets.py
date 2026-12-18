"""Extract candidate thermal parameters from datasheets for manual review."""
from __future__ import annotations
import io
import re
from urllib import request, parse
import ipaddress
try:
    from pypdf import PdfReader
except ImportError:
    PdfReader = None

NA = 'NA'
MAX_PDF_BYTES = 12 * 1024 * 1024

def _normalise_pdf_text(text: str) -> str:
    t = text or ""
    # common PDF oddities
    t = t.replace("\u00a0", " ")      # non-breaking space
    t = t.replace("℃", "°C")          # Murata and others use ℃
    t = t.replace("ºC", "°C")         # ºC -> °C
    t = t.replace("degC", "°C")

    # unify range separators
    t = t.replace("~", "-")
    t = t.replace("—", "-").replace("–", "-").replace("−", "-").replace("－", "-")
    t = re.sub(r"\bto\b", "-", t, flags=re.IGNORECASE)

    # collapse whitespace
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r"\n{2,}", "\n", t)
    return t

def _extract_reflow_fields_from_text(text: str) -> dict:
    """
    Best-effort regex extraction (RANGE STRINGS):
      - Tp (°C) -> e.g. "245–260 °C" or "260 °C"
      - time within 5°C of Tp (s/min) -> e.g. "20–40 s"
      - TAL (s/min) -> e.g. "60–90 s"
      - ramp up / cool down rate limits -> e.g. "3 °C/s" or "1–3 °C/s" or "60–180 °C/min"

    Returns strings with units, or "NA".
    """
    # Normalise whitespace
    t = re.sub(r"[ \t]+", " ", text)
    t = re.sub(r"\n{2,}", "\n", t)
    # Normalise pdf tables
    t = _normalise_pdf_text(text)

    def norm_dash(s: str) -> str:
        # unify hyphen variants to en-dash for display consistency
        return s.replace(" - ", "–").replace("-", "–").replace(" to ", "–")
    

    def find_range_value(patterns: list[str]) -> str:
        """
        Returns the first matched value string, normalised.
        Captures:
          group(1)=first number
          group(2)=optional separator ("-", "–", "to") and second number
          group(3)=unit
        """
        for pat in patterns:
            m = re.search(pat, t, flags=re.IGNORECASE | re.MULTILINE)
            if not m:
                continue

            a = m.group(1)
            b = m.group(2)  # may be None
            unit = (m.group(3) or "").strip()

            if b:
                raw = f"{a}-{b} {unit}".strip()
            else:
                raw = f"{a} {unit}".strip()

            return norm_dash(raw)

        return NA

    # --- Tp (°C) ---
    tp_patterns = [
        # Tp (°C): 260
        r"(?:Tp)\s*\(\s*°?\s*C\s*\)\s*[:=]?\s*(\d{2,3}(?:\.\d+)?)\s*(?:[–\-]|to)?\s*(\d{2,3}(?:\.\d+)?)?\s*(°?\s*C)?",
         # Existing Tp patterns...
        r"(?:Peak package body temperature|Peak temperature|Tp)\s*[:=]?\s*(\d{2,3}(?:\.\d+)?)\s*(?:-|–|to)?\s*(\d{2,3}(?:\.\d+)?)?\s*(°?\s*C)",
        # Table-style "Peak reflow temperature 240-260°C"
        r"(?:Peak\s+reflow\s+temperature|Reflow\s+peak\s+temperature|Peak\s+temperature\s*\(reflow\))\s*[:=]?\s*(\d{2,3}(?:\.\d+)?)\s*(?:-|–|to)?\s*(\d{2,3}(?:\.\d+)?)?\s*(°?\s*C)",
        # "Reflow soldering" / "Soldering temperature (reflow)"
        r"(?:Reflow\s+soldering\s+temperature|Soldering\s+temperature\s*\(reflow\)|Reflow\s+temperature)\s*[:=]?\s*(\d{2,3}(?:\.\d+)?)\s*(?:-|–|to)?\s*(\d{2,3}(?:\.\d+)?)?\s*(°?\s*C)",
    ]
    tp = find_range_value(tp_patterns)
    if tp != NA and "c" not in tp.lower():
        tp = f"{tp} °C"
    
    if tp == NA:
        tp = _find_temp_range_near(r"peak\s+reflow\s+temperature", t)
        if tp == NA:
            tp = _find_temp_range_near(r"reflow\s+temperature", t)

    # --- Time within 5°C of Tp (tP) ---
    within5_patterns = [
        r"(?:Time within\s*5\s*°?\s*C\s*(?:of)?\s*(?:peak|Tp|T[pP]))\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(?:[–\-]|to)?\s*(\d+(?:\.\d+)?)?\s*(s|sec|secs|seconds|min|mins|minutes)",
        r"(?:tP|tP\(?\s*within\s*5\s*°?\s*C\)?)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(?:[–\-]|to)?\s*(\d+(?:\.\d+)?)?\s*(s|sec|secs|seconds|min|mins|minutes)",
    ]
    within5 = find_range_value(within5_patterns)

    # Soak temperature/duration from explicitly labelled text only.
    # Unlabelled figure annotations are never assigned to a process phase.
    soaktemp_patterns = [
        r"(?:Soak(?:ing)?|Preheat)\s+temperature(?:\s+range)?\s*[:=]?\s*(\d{2,3}(?:\.\d+)?)\s*(?:-|–|to)\s*(\d{2,3}(?:\.\d+)?)\s*(°?\s*C)",
    ]
    soak_time_patterns = [
        r"(?:Soak(?:ing)?|Preheat)\s+(?:time|duration)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(?:-|–|to)\s*(\d+(?:\.\d+)?)\s*(s|sec|secs|seconds|min|mins|minutes)",
    ]
    soaktemp = find_range_value(soaktemp_patterns)
    soaktime = find_range_value(soak_time_patterns)

    # --- TAL ---
    tal_patterns = [
        r"(?:Time above liquidus|TAL)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(?:[–\-]|to)?\s*(\d+(?:\.\d+)?)?\s*(s|sec|secs|seconds|min|mins|minutes)",
        r"(?:Time above liquidus)\s*\(.*?TAL.*?\)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(?:[–\-]|to)?\s*(\d+(?:\.\d+)?)?\s*(s|sec|secs|seconds|min|mins|minutes)",
    ]
    tal = find_range_value(tal_patterns)

    # --- Ramp up ---
    ramp_up_patterns = [
        r"(?:Ramp[\- ]?up rate|Heating rate|Ramp rate)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(?:[–\-]|to)?\s*(\d+(?:\.\d+)?)?\s*(°?\s*C\s*/\s*s|°?\s*C\s*/\s*min)",
        r"(?:Ramp[\- ]?up)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(?:[–\-]|to)?\s*(\d+(?:\.\d+)?)?\s*(°?\s*C\s*/\s*s|°?\s*C\s*/\s*min)",
    ]
    ramp_up = find_range_value(ramp_up_patterns)
    ramp_up = ramp_up.replace("° C", "°C").replace("C /", "°C/").replace(" / ", "/")

    # --- Cool down ---
    cool_down_patterns = [
        r"(?:Ramp[\- ]?down rate|Cooling rate|Cool(?:ing)? rate)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(?:[–\-]|to)?\s*(\d+(?:\.\d+)?)?\s*(°?\s*C\s*/\s*s|°?\s*C\s*/\s*min)",
        r"(?:Ramp[\- ]?down|Cool(?:ing)?)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(?:[–\-]|to)?\s*(\d+(?:\.\d+)?)?\s*(°?\s*C\s*/\s*s|°?\s*C\s*/\s*min)",
    ]
    cool_down = find_range_value(cool_down_patterns)
    cool_down = cool_down.replace("° C", "°C").replace("C /", "°C/").replace(" / ", "/")

    return {
        "tp_c": tp,
        "soak_temp_c": soaktemp,
        "soak_time_s": soaktime,
        "time_within_5c_of_tp_s": within5,
        "tal_s": tal,
        "ramp_up_c_per_s": ramp_up,
        "cool_down_c_per_s": cool_down,
    }

def _find_temp_range_near(keyword: str, t: str) -> str:
    m = re.search(keyword, t, flags=re.IGNORECASE)
    if not m:
        return NA
    window = t[m.end(): m.end() + 250]
    # match "240-260 °C" or "240 °C" etc
    m2 = re.search(r"(\d{2,3}(?:\.\d+)?)\s*(?:-|–|to)?\s*(\d{2,3}(?:\.\d+)?)?\s*°?\s*C", window, flags=re.IGNORECASE)
    if not m2:
        return NA
    a = m2.group(1)
    b = m2.group(2)
    return f"{a}-{b} °C" if b else f"{a} °C"


def pdf_support() -> bool:
    return PdfReader is not None


def extract_pdf_text(pdf: bytes, max_pages: int = 25) -> str:
    if PdfReader is None:
        raise RuntimeError('pypdf is not installed; cannot extract PDF text')
    if not pdf.startswith(b'%PDF'):
        raise ValueError('Datasheet download is not a PDF')
    reader = PdfReader(io.BytesIO(pdf))
    pages = []
    for i, page in enumerate(reader.pages):
        if i >= max_pages:
            break
        try:
            pages.append(page.extract_text() or '')
        except Exception:
            pages.append('')
    return '\n'.join(pages)


def _public_https_url(url: str) -> bool:
    try:
        p = parse.urlparse(url)
        if p.scheme != 'https' or not p.hostname or p.username or p.password:
            return False
        host = p.hostname.casefold()
        if host in ('localhost', 'localhost.localdomain') or host.endswith(('.local', '.internal')):
            return False
        try:
            ip = ipaddress.ip_address(host)
            return ip.is_global
        except ValueError:
            return True
    except (ValueError, AttributeError):
        return False


def inspect_datasheet(mpn: str, url: str, *, opener=request.urlopen) -> dict:
    result = {'mpn': mpn, 'status':'not_checked', 'reflow':{}, 'source_url':url,
              'snippet':'', 'warning':'Unreviewed machine extraction — no effect on aggregation'}
    if not url or not _public_https_url(url):
        result['status'] = 'no_public_pdf_url'
        return result
    if PdfReader is None:
        result['status'] = 'pypdf_not_installed'
        return result
    try:
        req = request.Request(url, headers={'User-Agent':'ReflowProfiler/1.0', 'Accept':'application/pdf'})
        with opener(req, timeout=20) as response:
            if hasattr(response, 'geturl') and not _public_https_url(response.geturl()):
                raise ValueError('Unsafe datasheet redirect')
            data = response.read(MAX_PDF_BYTES + 1)
        if len(data) > MAX_PDF_BYTES:
            raise ValueError('PDF exceeds 12 MB limit')
        text = extract_pdf_text(data)
        if not text.strip():
            result['status'] = 'unreadable_pdf'
            return result
        values = _extract_reflow_fields_from_text(text)
        result['reflow'] = {key:value for key,value in values.items() if value != NA}
        match = re.search(r'(reflow|liquidus|peak temperature|ramp|cooling)', text, re.I)
        if match:
            result['snippet'] = re.sub(r'\s+', ' ', text[max(0,match.start()-90):match.end()+220])
        result['status'] = 'extracted_unverified' if result['reflow'] else 'no_reflow_values'
    except Exception as exc:
        # Do not expose environment/network credentials in an exception string.
        result['status'] = 'pdf_error'
        result['warning'] = f'PDF could not be inspected ({type(exc).__name__})'
    return result

# OCR reads labels and values only. Graphs require manual review.

def ocr_support() -> bool:
    import shutil
    try:
        import pytesseract
        from PIL import Image
        return bool(shutil.which('tesseract'))
    except ImportError:
        return False


def _ocr_image_bytes(data: bytes) -> str:
    from PIL import Image
    import pytesseract
    img = Image.open(io.BytesIO(data))
    img.verify()
    img = Image.open(io.BytesIO(data))
    if img.width * img.height > 20_000_000:
        raise ValueError('Image dimensions exceed local OCR limit')
    return pytesseract.image_to_string(img)


def _ocr_pdf_pages(data: bytes, max_pages: int = 12) -> str:
    import fitz
    import pytesseract
    from PIL import Image
    doc = fitz.open(stream=data, filetype='pdf')
    texts = []
    try:
        for page in list(doc)[:max_pages]:
            pix = page.get_pixmap(matrix=fitz.Matrix(1.5, 1.5), alpha=False)
            img = Image.frombytes('RGB', [pix.width, pix.height], pix.samples)
            texts.append(pytesseract.image_to_string(img))
    finally:
        doc.close()
    return '\n'.join(texts)


def inspect_uploaded_document(mpn: str, content: bytes, name: str) -> dict:
    """Read operator-selected PDF/PNG/JPEG. Everything stays on this PC.

    Provides *suggestions* and OCR text, never validated manufacturing limits.
    """
    name = (name or 'document').replace('\\', '/').split('/')[-1][:180]
    lower = name.casefold()
    result = {'mpn': mpn, 'status': 'not_checked', 'reflow': {},
              'source_url': '', 'local_document': name, 'snippet': '',
              'warning': 'Review original manufacturer figure before approval'}
    if len(content) > MAX_PDF_BYTES:
        raise ValueError('Document exceeds 12 MB limit')
    if lower.endswith('.pdf'):
        if not content.startswith(b'%PDF'):
            raise ValueError('Selected file is not a PDF')
        text = extract_pdf_text(content) if pdf_support() else ''
        fields = _extract_reflow_fields_from_text(text) if text else {}
        if (not any(v != NA for v in fields.values()) and ocr_support()):
            try:
                text = text + '\n' + _ocr_pdf_pages(content)
            except (ImportError, RuntimeError, ValueError):
                pass
    elif lower.endswith(('.png', '.jpg', '.jpeg', '.webp')):
        if not ocr_support():
            result['status'] = 'ocr_unavailable'
            result['warning'] = 'Install Tesseract OCR + pytesseract + Pillow locally, or enter figure values manually'
            return result
        text = _ocr_image_bytes(content)
    else:
        raise ValueError('Select a PDF, PNG, JPG or WEBP file')
    if not text.strip():
        result['status'] = 'text_unavailable'
        result['warning'] = 'No extractable text. OCR is optional; use manual values if unavailable.'
        return result
    fields = _extract_reflow_fields_from_text(text)
    # Keep OCR/text for visual checking; truncation avoids oversized web payloads.
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    relevant = [ln for ln in lines if re.search(r'(soak|preheat|reflow|peak|ramp|cool|liquidus|sec|°\s*C)', ln, re.I)]
    result['snippet'] = ' / '.join(relevant[:18])[:1400]
    result['reflow'] = {k:v for k,v in fields.items() if v != NA}
    result['status'] = 'extracted_unverified' if result['reflow'] else 'graph_or_text_review_needed'
    return result
