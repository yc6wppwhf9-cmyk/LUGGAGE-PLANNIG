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
}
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
    return h


def _missing(kind, h):
    if kind == 'stock':
        miss = [x for x in ['Available'] if hk(x) not in h]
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
                if not code and not name:
                    r.fail('Add a component name or code.')
                if BAD_CHARS.search(code + name) or len(name) > 200:
                    r.fail('Check the component name or code.')
                key = norm(code or name)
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


def parse_upload(kind, filename, data):
    """Returns (rows, summary). Raises UserError with every problem found."""
    sheets = [(n, r) for n, r in read_sheets(filename, data) if any(any(clean(v) for v in row) for row in r)]
    if not sheets:
        raise UserError('The file has no data.')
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
    summary = f'{len(rows)} rows from {filename}'
    if len(used) > 1:
        summary += f' · {len(used)} sheets: {", ".join(used)}'
    if ignored:
        summary += f' · ignored sheet{"s" if len(ignored) > 1 else ""} without these headers: {", ".join(ignored)}'
    if skipped:
        summary += f' · {skipped} non-material rows skipped'
    return rows, summary
