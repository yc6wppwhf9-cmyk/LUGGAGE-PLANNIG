"""Read uploaded Excel/CSV files and check them row by row.

Every problem in a file is reported at once (up to a limit), so a planner fixes the sheet in
one go instead of re-uploading row by row. Excel files are read sheet by sheet: sheets
without the expected headers (lookup lists, notes) are skipped when another sheet has them.
"""
import csv
import io
import re

from openpyxl import load_workbook

from .errors import UserError

FORMATS = {
    'bom': {
        'title': 'Bill of materials',
        'headers': ['FG INV', 'ITEM_NAME', 'RM INV', 'DEPARTMENT', 'COMPONENT NAME', 'COMPONENT_QUANTITY'],
        'optional': [],
    },
    'plan': {
        'title': 'Production plan',
        'headers': ['Plant', 'FG INV', 'Planned packs'],
        'optional': ['Channel', 'PO', 'Rate'],
    },
    'stock': {
        'title': 'Plant stock',
        'headers': ['Component Code', 'Component', 'Unit', 'Available'],
        'optional': [],
    },
    'packing': {
        'title': 'Packing list',
        'headers': ['Component Code', 'Component', 'Unit', 'Qty'],
        'optional': ['Container'],
    },
}
QTY_ALIASES = {'qty', 'quantity', 'shipped qty', 'packed qty', 'dispatch qty', 'dispatched qty', 'total qty', 'pcs'}
CONTAINER_ALIASES = {'container', 'container no', 'container number', 'cntr no', 'invoice', 'invoice no'}
FG_ALIASES = {'mfg inv', 'sku', 'fg', 'fg code', 'fg sku', 'item code'}
OPEN_PO = {'stock', 'open', 'open stock', 'na', 'n/a', '-'}
MAX_ERRORS = 8
BAD_CHARS = re.compile(r'[<>\x00-\x1f]')


def hk(v):
    return re.sub(r'[\s_]+', ' ', str(v or '').strip().lower())


def clean(v):
    if v is None:
        return ''
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def norm(v):
    """Matching key: case and spacing do not matter ("ZIP 8  ANT" == "zip 8 ant")."""
    return re.sub(r'\s+', ' ', clean(v)).lower()


def tidy(v):
    return re.sub(r'\s+', ' ', clean(v))


# ------------------------------------------------------------------ reading files

def read_sheets(filename, data):
    name = (filename or '').lower()
    if name.endswith('.xlsx') or name.endswith('.xlsm'):
        try:
            wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception:
            raise UserError('This Excel file could not be read. Save it again as .xlsx and retry.')
        sheets = []
        for ws in wb.worksheets:
            rows = [list(r) for r in ws.iter_rows(values_only=True)]
            sheets.append((ws.title, rows))
        wb.close()
        return sheets
    if name.endswith('.xls'):
        raise UserError('Old .xls files are not supported. Save the file as .xlsx (Excel Workbook) and upload again.')
    try:
        text = data.decode('utf-8-sig')
    except UnicodeDecodeError:
        text = data.decode('latin-1')
    delim = '\t' if text.count('\t') > text.count(',') else ','
    return [(filename or 'file', list(csv.reader(io.StringIO(text), delimiter=delim)))]


# ------------------------------------------------------------------ checking rows

class _Row:
    def __init__(self, header, values, line):
        self.h, self.v, self.line = header, values, line

    def get(self, name):
        k = hk(name)
        if k not in self.h:
            return ''
        i = self.h.index(k)
        return clean(self.v[i]) if i < len(self.v) else ''

    def fail(self, msg):
        raise UserError(f'Row {self.line}: {msg}')

    def text(self, name, required=True):
        s = self.get(name)
        if not s:
            if required:
                self.fail(f'{name} is empty.')
            return ''
        if len(s) > 200 or BAD_CHARS.search(s):
            self.fail(f'{name} has odd characters or is too long.')
        return s

    def number(self, name, minimum=0.0, whole=False, required=True):
        s = self.get(name).replace(',', '')
        if s == '' and not required:
            return None
        try:
            n = float(s)
        except ValueError:
            self.fail(f'{name} must be a number{" above 0" if minimum > 0 else ""} (found "{self.get(name)}").')
        if n != n or n < minimum or n > 1e12 or (minimum > 0 and n == 0):
            self.fail(f'{name} must be a number{" above 0" if minimum > 0 else ""} (found "{self.get(name)}").')
        if whole:
            if not float(n).is_integer():
                self.fail(f'{name} must be a whole number (found "{self.get(name)}").')
            return int(n)
        return round(n, 6)


def _header(kind, row):
    h = [hk(v) for v in row]
    if kind in ('bom', 'plan') and 'fg inv' not in h:
        for i, v in enumerate(h):
            if v in FG_ALIASES:
                h[i] = 'fg inv'
                break
    if kind == 'packing':
        for names, to in ((QTY_ALIASES, 'qty'), (CONTAINER_ALIASES, 'container')):
            if to not in h:
                for i, v in enumerate(h):
                    if v in names:
                        h[i] = to
                        break
    return h


def _missing(kind, h):
    if kind in ('stock', 'packing'):
        miss = [x for x in ['Available' if kind == 'stock' else 'Qty'] if hk(x) not in h]
        if 'component' not in h and 'component code' not in h:
            miss.append('Component or Component Code')
        return miss
    return [x for x in FORMATS[kind]['headers'] if hk(x) not in h]


def parse_sheet(kind, rows):
    rows = [r for r in rows if any(clean(v) for v in r)]
    if not rows:
        raise UserError('The sheet is empty.')
    h = _header(kind, rows[0])
    miss = _missing(kind, h)
    if miss:
        f = FORMATS[kind]
        raise UserError(f'Missing column{"s" if len(miss) > 1 else ""}: {", ".join(miss)}. '
                        f'The {f["title"].lower()} needs these headers in row 1: {", ".join(f["headers"])}.')
    out, errors, skipped, seen = [], [], 0, {}
    for i, values in enumerate(rows[1:], start=2):
        r = _Row(h, values, i)
        try:
            if kind == 'bom':
                if not r.get('RM INV'):
                    q = r.get('COMPONENT_QUANTITY').replace(',', '')
                    try:
                        float(q)
                        is_num = True
                    except ValueError:
                        is_num = False
                    if q and is_num:
                        r.fail('RM INV is empty but COMPONENT_QUANTITY is a number. Add the RM INV or delete the row.')
                    skipped += 1  # a cost or process line such as BASIC, BARCODE, MAKING
                    continue
                fg, rm = r.text('FG INV'), r.text('RM INV')
                if norm(fg) == norm(rm):
                    skipped += 1  # a routing step that names the FG itself
                    continue
                qty = r.number('COMPONENT_QUANTITY', 1e-9)
                key = (norm(fg), norm(rm))
                if key in seen:  # same RM in two departments: add up
                    seen[key]['qty'] = round(seen[key]['qty'] + qty, 6)
                    continue
                rec = {'fg': fg, 'item': tidy(r.get('ITEM_NAME')), 'rm': rm, 'dept': tidy(r.get('DEPARTMENT')),
                       'component': tidy(r.get('COMPONENT NAME')) or rm, 'qty': qty}
                seen[key] = rec
                out.append(rec)
            elif kind == 'plan':
                p = norm(r.get('Plant'))
                plant = 'B15' if p == 'b15' else 'Cosmus' if p in ('cosmus', 'cosmous') else ''
                if not plant:
                    r.fail('Plant must be B15 or Cosmus.')
                po = r.text('PO', required=False)
                if norm(po) in OPEN_PO:
                    po = ''
                out.append({'plant': plant, 'sku': r.text('FG INV'), 'q': r.number('Planned packs', 1, whole=True),
                            'channel': r.text('Channel', required=False), 'po': po,
                            'rate': r.number('Rate', 0, required=False)})
            else:
                code, name = r.get('Component Code'), tidy(r.get('Component'))
                # ERP exports often put the code under "Component" and the name in its own column
                alt = tidy(r.get('Material name') or r.get('Component name') or r.get('Description'))
                if alt and not code:
                    code, name = r.get('Component'), alt
                if not code and not name:
                    r.fail('Add a component name or code.')
                if BAD_CHARS.search(code + name) or len(name) > 200:
                    r.fail('Check the component name or code.')
                key = norm(code or name)
                if kind == 'packing':
                    # a packing list has one row per carton or pallet: add the same component up
                    q = r.number('Qty', 0)
                    if key in seen:
                        seen[key]['qty'] = round(seen[key]['qty'] + q, 6)
                        continue
                    rec = {'code': code, 'component': name or code, 'unit': tidy(r.get('Unit')), 'qty': q,
                           'container': tidy(r.get('Container'))[:60]}
                    seen[key] = rec
                    out.append(rec)
                    continue
                if key in seen:
                    r.fail(f'Component {code or name} is listed twice.')
                seen[key] = 1
                out.append({'code': code, 'component': name or code, 'unit': tidy(r.get('Unit')),
                            'qty': r.number('Available', 0)})
        except UserError as e:
            errors.append(str(e))
    if errors:
        more = f'\n… and {len(errors) - MAX_ERRORS} more.' if len(errors) > MAX_ERRORS else ''
        lead = f'{len(errors)} rows need fixing.\n' if len(errors) > 1 else ''
        raise UserError(lead + '\n'.join(errors[:MAX_ERRORS]) + more)
    return out, skipped


# ------------------------------------------------------------------ supplier invoices

CJK = re.compile(r'[\u3000-\u303f\u3400-\u9fff\uf900-\ufaff]+')
WIDE = str.maketrans({'（': '(', '）': ')', '：': ':', '，': ',', '；': ';', '　': ' '})
INVOICE_END = re.compile(r'^(remarks|deliver|payment|beneficiary|bank|a/c|buyer|buyyer|seller|total)\b', re.I)


def supplier_text(v):
    """A supplier's description as plain text: no Chinese, ASCII brackets, single spaces."""
    s = CJK.sub(' ', clean(v).translate(WIDE))
    s = re.sub(r'\s+', ' ', s)
    s = re.sub(r'\(\s+', '(', re.sub(r'\s+\)', ')', s))
    return s.strip(' -·')


def _num(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v) if v == v and 0 < v < 1e12 else None
    try:
        n = float(clean(v).replace(',', ''))
    except ValueError:
        return None
    return n if n == n and 0 < n < 1e12 else None


def parse_invoice(sheets):
    """A supplier's proforma invoice or detailed packing list, laid out for people.

    Finds the row with DESCRIPTION and QUANTITY headers. Below it, a line with a description but
    no quantity is a group heading ("ITEM NO: WHEELS (Priority)") or a note; a line with both is
    an item, named "<group> · <description>"; a quantity alone is a subtotal. The unit is the
    cell right of the quantity. The container number is read from a "container no" header cell.
    Returns (rows, summary) or None when no sheet looks like this.
    """
    out, seen, notes, subtotals, container, invoice = [], {}, 0, 0, '', ''
    for _, rows in sheets:
        d = q = start = None
        for i, r in enumerate(rows):
            for j, v in enumerate(r):
                t = hk(v)
                if not invoice:
                    m = re.search(r'invoice\s*no\.?\s*[:：]\s*([^\s,]+)', clean(v), re.I)
                    if m:
                        invoice = m.group(1)
                if t.rstrip('.') in CONTAINER_ALIASES and not container:
                    below = next((clean(x[j]) for x in rows[i + 1:i + 4] if j < len(x) and clean(x[j])), '')
                    container = tidy(below)[:60]
            if start is None:
                h = [hk(v).rstrip('.') for v in r]
                dj = next((j for j, t in enumerate(h) if t in ('description', 'descriptions', 'description of goods', 'item description')), None)
                qj = next((j for j, t in enumerate(h) if t.startswith('quantit') or t in ('qty', 'pcs', 'qty.')), None)
                if dj is not None and qj is not None:
                    d, q, start = dj, qj, i + 1
        if start is None:
            continue
        group = ''
        for r in rows[start:]:
            first = clean(r[0]) if r else ''
            if INVOICE_END.match(first):
                break
            desc = supplier_text(r[d]) if d < len(r) else ''
            qty = _num(r[q]) if q < len(r) else None
            unit = tidy(r[q + 1]) if q + 1 < len(r) else ''
            if desc and qty is None:
                m = re.match(r'item\s*no\.?\s*:?\s*(.*)', desc, re.I)
                if m:
                    group = m.group(1).strip()
                else:
                    notes += 1
                continue
            if qty is None:
                continue
            if not desc:
                subtotals += 1
                continue
            name = f'{group} · {desc}' if group else desc
            name = name[:200]
            k = norm(name)
            if k in seen:
                seen[k]['qty'] = round(seen[k]['qty'] + qty, 6)
                continue
            rec = {'code': '', 'component': name, 'unit': unit[:40], 'qty': round(qty, 6), 'container': '', 'supplier': True}
            seen[k] = rec
            out.append(rec)
    if not out:
        return None
    for r in out:
        r['container'] = container or invoice[:60]
    summary = f'{len(out)} lines from the supplier invoice' + (f' {invoice}' if invoice else '')
    if subtotals:
        summary += f' · {subtotals} subtotal rows skipped'
    return out, summary


def parse_upload(kind, filename, data):
    """Returns (rows, summary). Raises UserError with every problem found."""
    sheets = [(n, r) for n, r in read_sheets(filename, data) if any(any(clean(v) for v in row) for row in r)]
    if not sheets:
        raise UserError('The file has no data.')
    if kind == 'packing':
        try:
            return _parse_upload(kind, filename, sheets)
        except UserError as e:
            if 'Missing column' not in str(e):
                raise
            inv = parse_invoice(sheets)
            if inv:
                return inv
            raise UserError(f'{e} A supplier invoice also works if it has DESCRIPTION and QUANTITY columns.')
    return _parse_upload(kind, filename, sheets)


def _parse_upload(kind, filename, sheets):
    rows, used, ignored, skipped, first_missing = [], [], [], 0, None
    for name, sheet in sheets:
        try:
            part, sk = parse_sheet(kind, sheet)
        except UserError as e:
            msg = f'Sheet "{name}": {e}' if len(sheets) > 1 else str(e)
            if str(e).startswith('Missing column') and len(sheets) > 1:
                ignored.append(name)
                first_missing = first_missing or msg
                continue
            raise UserError(msg)
        rows.extend(part)
        skipped += sk
        used.append(f'{name} ({len(part)})')
    if not used:
        raise UserError(first_missing or 'The file has no data.')
    if kind == 'bom' and len(used) > 1:  # the same FG|RM on two sheets: add up
        merged = {}
        for r in rows:
            k = (norm(r['fg']), norm(r['rm']))
            if k in merged:
                merged[k]['qty'] = round(merged[k]['qty'] + r['qty'], 6)
            else:
                merged[k] = r
        rows = list(merged.values())
    if kind == 'packing' and len(used) > 1:  # the same component on two sheets: add up
        merged = {}
        for r in rows:
            k = norm(r['code'] or r['component'])
            if k in merged:
                merged[k]['qty'] = round(merged[k]['qty'] + r['qty'], 6)
            else:
                merged[k] = r
        rows = list(merged.values())
    summary = f'{len(rows)} rows from {filename}'
    if len(used) > 1:
        summary += f' · {len(used)} sheets: {", ".join(used)}'
    if ignored:
        summary += f' · ignored sheet{"s" if len(ignored) > 1 else ""} without these headers: {", ".join(ignored)}'
    if skipped:
        summary += f' · {skipped} non-material rows skipped'
    return rows, summary
