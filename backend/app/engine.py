"""Planning maths. Pure functions over plain dicts, so they are easy to test.

Terms
  item      one plan line group: plant + FG + channel + PO
  lot       a production batch of an item (stage 0..3; 3 = packed, waiting for barcode;
            a job worker's packs must first be received back)
  released  packs barcoded and released from production
  open      released packs on sale to distributors (open pool lines only)
  reserved  released packs held for the line's customer PO
"""
import math

from .config import JOB_WORKERS
from .errors import UserError
from .parsing import norm

STAGES = ['Shell moulding', 'Assembly', 'Packing', 'Packed']


def rnd(n):
    return round(n + 0.0, 6)


def dms_rates(lines):
    """{line id: rate the DMS charges} for one SKU's open-pool lines, None where no valid rate is set.
    This month's rate also applies to stock carried over from earlier months."""
    def valid(r):
        return r if r is not None and math.isfinite(r) and r > 0 else None
    now = next((valid(x['rate']) for x in lines if not x['carried'] and valid(x['rate'])), None)
    return {x['id']: now if now and x['carried'] else valid(x['rate']) for x in lines}


def po_history(months):
    """{(po, sku): {total, sent}} from closed months' plan lines, oldest month first.
    The PO quantity is what the first plan with the PO said. It grows only when a later plan was
    knowingly sent for more than was left."""
    out = {}
    for lines in months:
        now = {}
        for l in lines:
            if l['po']:
                m = now.setdefault((norm(l['po']), norm(l['sku'])), {'carry': 0, 'plan': 0, 'ordered': 0, 'sent': 0})
                if l['carried_in']:
                    m['carry'] += l['plan']
                else:
                    m['plan'] += l['plan']
                    m['ordered'] += l.get('ordered', l['plan'])
                m['sent'] += l['dispatched']
        for k, m in now.items():
            h = out.get(k)
            if not h:
                h = out[k] = {'total': m['carry'] + m['ordered'], 'sent': 0}
            elif m['plan']:
                h['total'] = max(h['total'], h['sent'] + m['carry'] + m['plan'])
            h['sent'] += m['sent']
    return out


def po_balance(items, history):
    """{item id: {total, sent, carried, left, over}} for this month's lines of a PO seen in earlier months.
    left is what this month may still plan; over is how much the plan (draft) goes beyond it."""
    carry, plan = {}, {}
    key = lambda x: (norm(x['po']), norm(x['sku']))
    for x in items:
        if x['po']:
            d, q = (carry, x['plan']) if x['carried'] else (plan, x['draft'])
            d[key(x)] = d.get(key(x), 0) + q
    out = {}
    for x in items:
        h = history.get(key(x)) if x['po'] and not x['carried'] else None
        if h:
            left = max(0, h['total'] - h['sent'] - carry.get(key(x), 0))
            out[x['id']] = {**h, 'carried': carry.get(key(x), 0), 'left': left, 'over': max(0, plan[key(x)] - left)}
    return out


def explode(bom_rows):
    """Break sub-assemblies (an RM INV that is itself an FG INV in the file) down to raw
    materials. Returns ({fg_key: [{key, code, name, qty}]}, {fg_key: {sku, name}}, subs)."""
    raw, info = {}, {}
    for r in bom_rows:
        k = norm(r['fg'])
        raw.setdefault(k, []).append(r)
        info.setdefault(k, {'sku': r['fg'], 'name': r.get('item') or r['fg']})
    boms, busy, subs = {}, set(), set()

    def go(k):
        if k in boms:
            return boms[k]
        if k in busy:
            raise UserError(f'The BOM loops back on itself at {k.upper()}.')
        busy.add(k)
        acc = {}
        for b in raw[k]:
            c = norm(b['rm'])
            if c == k:
                continue
            parts = [(s, s['qty'] * b['qty']) for s in go(c)] if c in raw else [
                ({'key': c, 'code': b['rm'], 'name': b['component']}, b['qty'])]
            if c in raw:
                subs.add(c)
            for s, q in parts:
                cur = acc.get(s['key'])
                if cur:
                    cur['qty'] = rnd(cur['qty'] + q)
                else:
                    acc[s['key']] = {'key': s['key'], 'code': s['code'], 'name': s['name'], 'qty': rnd(q)}
        busy.discard(k)
        boms[k] = list(acc.values())
        return boms[k]

    for k in list(raw):
        go(k)
    return boms, info, subs


def group_plan(plan_rows, boms, info):
    """Plan rows -> items (same plant, FG, channel and PO add up). Every FG must have a BOM."""
    missing = [f'Row {i + 2}: {r["sku"]}' for i, r in enumerate(plan_rows) if norm(r['sku']) not in boms]
    if missing:
        more = f'\n… and {len(missing) - 8} more.' if len(missing) > 8 else ''
        raise UserError(f'The plan has {len(missing)} FG INV{"s" if len(missing) > 1 else ""} with no BOM. '
                        'Load their BOM first or fix the code:\n' + '\n'.join(missing[:8]) + more)
    items, order = {}, []
    for i, r in enumerate(plan_rows):
        k = (r['plant'], norm(r['sku']), norm(r.get('channel')), norm(r.get('po')))
        if k in items:
            x = items[k]
            if x['rate'] is None:
                x['rate'] = r.get('rate')
            elif r.get('rate') is not None and r['rate'] != x['rate']:
                raise UserError(f'The plan has two rates for {r["sku"]} on the same channel and PO: '
                                f'{x["rate"]} and {r["rate"]}.')
            x['plan'] += r['q']
            x['draft'] += r['q']
            if x['po']:
                x['ordered'] += r['q']
            continue
        fk = norm(r['sku'])
        po = r.get('po') or ''
        x = {'priority': len(order) + 1, 'plant': r['plant'], 'sku': info[fk]['sku'], 'name': info[fk]['name'],
             'channel': r.get('channel') or ('Customer PO' if po else 'Open stock'), 'po': po,
             'rate': r.get('rate'), 'plan': r['q'], 'draft': r['q'], 'released': 0, 'open': 0, 'reserved': 0,
             'dispatched': 0, 'ordered': r['q'] if po else 0,
             'bom': [{'key': c['key'], 'qty': c['qty']} for c in boms[fk]]}
        items[k] = x
        order.append(k)
    return [items[k] for k in order]


def coverage_at_import(plan_rows, boms, stock):
    """What the opening stock covers, line by line in file order. stock: {plant: {key: qty}}."""
    bal = {p: dict(m) for p, m in stock.items()}
    made = 0
    for r in plan_rows:
        b = bal.setdefault(r['plant'], {})
        comps = boms[norm(r['sku'])]
        caps = [math.floor(rnd(max(0, b.get(c['key'], 0)) / c['qty'])) for c in comps] or [0]
        make = min(r['q'], *caps)
        for c in comps:
            b[c['key']] = rnd(b.get(c['key'], 0) - c['qty'] * make)
        made += make
    return {'planned': sum(r['q'] for r in plan_rows), 'buildable': made}


def to_return(lot):
    """Packed at the job worker and not back yet: these cannot be barcoded or sold."""
    return lot['qty'] - lot['received'] if lot['stage'] == 3 and lot['plant'] in JOB_WORKERS else 0


class Snapshot:
    """Everything needed to answer 'where do we stand', loaded once per request."""

    def __init__(self, items, lots, bookings, orders, materials, requests):
        self.items = {x['_id']: x for x in items}
        self.order = [x['_id'] for x in sorted(items, key=lambda x: x['priority'])]
        self.lots, self.bookings, self.orders, self.requests = lots, bookings, orders, requests
        self.mat = {(m['plant'], m['key']): m for m in materials}

    # --- packs
    def work(self, i, stage=None):
        return sum(l['qty'] for l in self.lots if l['item_id'] == i and (stage is None or stage(l['stage'])))

    def returning(self, i):
        return sum(to_return(l) for l in self.lots if l['item_id'] == i)

    def left(self, i):
        x = self.items[i]
        return x['plan'] - x['released'] - self.work(i)

    def queued(self, i):
        return sum(b['qty'] - b['allocated'] - b.get('sent', 0) for b in self.bookings
                   if b['item_id'] == i and b['state'] == 'Active' and b['source'] == 'Incoming')

    def free(self, i):
        return 0 if self.items[i]['po'] else self.work(i) - self.queued(i)

    def held(self, i):
        return sum(b['allocated'] for b in self.bookings if b['item_id'] == i and b['state'] == 'Active')

    def to_ship(self, i):
        return sum(l['qty'] for o in self.orders if o['status'] == 'Processing' for l in o['lines'] if l['item_id'] == i)

    def shipped(self, i):
        x = self.items[i]
        if x['po']:
            return x['dispatched']
        return (sum(l['qty'] for o in self.orders if o['status'] == 'Dispatched' for l in o['lines'] if l['item_id'] == i)
                + sum(b.get('sent', 0) for b in self.bookings if b['item_id'] == i))

    # --- material
    def on(self, plant, key):
        m = self.mat.get((plant, key))
        return m['on_hand'] if m else 0

    def can(self, i):
        x = self.items[i]
        caps = [math.floor(rnd(max(0, self.on(x['plant'], c['key'])) / c['qty'])) for c in x['bom'] if c['qty'] > 0]
        return max(0, min(caps)) if caps else 0

    def limited_by(self, i):
        x, c = self.items[i], self.can(i)
        return [self.mat[(x['plant'], b['key'])]['name'] for b in x['bom']
                if b['qty'] > 0 and (x['plant'], b['key']) in self.mat
                and math.floor(rnd(max(0, self.on(x['plant'], b['key'])) / b['qty'])) == c]

    def open_requests(self, plant, key):
        return [r for r in self.requests if r['plant'] == plant and r['key'] == key and r['status'] == 'Requested']

    def fg_short(self, with_transit=False):
        """Line by line in priority order: what each FG can start now and what blocks the rest."""
        rows = []
        bal = {k: m['on_hand'] + (m['in_transit'] if with_transit else 0) for k, m in self.mat.items()}
        for i in self.order:
            x = self.items[i]
            rem = max(0, self.left(i))
            use = [c for c in x['bom'] if c['qty'] > 0]
            make = min([rem] + [math.floor(rnd(max(0, bal.get((x['plant'], c['key']), 0)) / c['qty'])) for c in use]) if use else 0
            comps = []
            for c in use:
                k = (x['plant'], c['key'])
                need, have = rnd(c['qty'] * rem), rnd(max(0, bal.get(k, 0)))
                if need > have:
                    m = self.mat.get(k, {})
                    comps.append({'key': c['key'], 'code': m.get('code', ''), 'name': m.get('name', c['key']),
                                  'unit': m.get('unit', ''), 'per': c['qty'], 'need': need, 'have': have,
                                  'short': rnd(need - have), 'allows': math.floor(rnd(have / c['qty']))})
            comps.sort(key=lambda c: c['allows'])
            for c in use:
                k = (x['plant'], c['key'])
                bal[k] = rnd(bal.get(k, 0) - c['qty'] * make)
            rows.append({'item_id': i, 'plant': x['plant'], 'to_start': rem, 'can_start': make,
                         'blocked': rem - make, 'short': comps})
        return rows

    def material_rows(self, use_draft=False):
        """Per plant component: what the rest of the plan needs against stock, transit and requests."""
        need = {}
        for i in self.order:
            x = self.items[i]
            rest = max(0, self.left(i) + (x['draft'] - x['plan'] if use_draft else 0))
            for c in x['bom']:
                k = (x['plant'], c['key'])
                need[k] = rnd(need.get(k, 0) + rest * c['qty'])
        out = []
        for k, m in self.mat.items():
            n = need.get(k, 0)
            if not (m['on_hand'] or m['in_transit'] or k in need):
                continue
            reqs = self.open_requests(*k)
            req = rnd(sum(r['qty'] for r in reqs))
            gap = rnd(n - m['on_hand'] - m['in_transit'] - req)
            if m['on_hand'] >= n:
                st = 'Covered' if n > 0 else 'Not needed'
            elif m['on_hand'] + m['in_transit'] >= n:
                st = 'Awaiting transit'
            elif gap <= 0:
                st = 'Requested'
            else:
                st = 'Short'
            out.append({'plant': k[0], 'key': k[1], 'code': m.get('code', ''), 'name': m['name'], 'unit': m.get('unit', ''),
                        'need': n, 'on_hand': m['on_hand'], 'in_transit': m['in_transit'], 'requested': req,
                        'requests': [r['no'] for r in reqs], 'short': max(0, gap), 'status': st})
        rank = {'Short': 0, 'Requested': 1, 'Awaiting transit': 2, 'Covered': 3, 'Not needed': 4}
        out.sort(key=lambda r: (rank[r['status']], -r['short'], r['plant'], r['name']))
        return out

    def dms_skus(self):
        """What distributors see: open stock and free incoming per FG, open-pool lines only."""
        m, lines = {}, {}
        for i in self.order:
            x = self.items[i]
            if x['po']:
                continue
            lines.setdefault(x['sku'], []).append(x)
            s = m.setdefault(x['sku'], {'sku': x['sku'], 'name': x['name'], 'rate': None, 'open': 0,
                                        'incoming': 0, 'next_ready': None})
            s['open'] += x['open']
            s['incoming'] += max(0, self.free(i))
            for l in self.lots:
                if l['item_id'] == i and (not s['next_ready'] or l['eta'] < s['next_ready']):
                    s['next_ready'] = l['eta']
        for k, s in m.items():
            rates = dms_rates(lines[k])
            s['rate'] = next((r for r in rates.values() if r), None)
            # what can be ordered now, or later when nothing is open yet, must have one clear rate
            sells = [x['id'] for x in lines[k] if x['open']] or list(rates)
            s['orderable'] = len({rates[i] for i in sells}) == 1 and rates[sells[0]] is not None
        return list(m.values())
