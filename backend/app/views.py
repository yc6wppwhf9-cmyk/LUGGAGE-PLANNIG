"""Read models: what each screen shows, computed from one snapshot so every figure on a
page agrees with every other."""
from sqlalchemy import select

from . import db as T
from .db import get_meta, read, rows as fetch
from .config import HOME
from .engine import STAGES, to_return
from .service import cycle as _cycle, expire_holds, po_balances, settings as _settings, snapshot as _snapshot


async def snap():
    await expire_holds()
    async with read() as c:
        return await _snapshot(c)


async def cycle():
    async with read() as c:
        return await _cycle(c)


async def settings():
    async with read() as c:
        return await _settings(c)


async def sync_meta():
    async with read() as c:
        return await get_meta(c, 'sync', {'v': 0, 'at': None})


def _id(v):
    return str(v)


def item_row(s, i):
    x = s.items[i]
    # carried lines sort first internally; show them as carried, not as a negative priority
    return {'id': _id(i), 'priority': '↩' if x['carried'] else x['priority'], 'plant': x['plant'], 'sku': x['sku'], 'name': x['name'],
            'channel': x['channel'], 'po': x['po'], 'rate': x['rate'], 'plan': x['plan'], 'draft': x['draft'],
            'ordered': x['ordered'], 'produced': x['released'], 'in_process': s.work(i),
            'packed': s.work(i, lambda st: st == 3), 'returning': s.returning(i), 'to_start': max(0, s.left(i)), 'can_make': s.can(i),
            'limited_by': s.limited_by(i), 'open': x['open'], 'reserved': x['reserved'], 'held': s.held(i),
            'free_incoming': max(0, s.free(i)), 'to_ship': s.to_ship(i), 'dispatched': s.shipped(i),
            'started': x['plan'] - s.left(i), 'scrapped': x['scrapped'], 'carried': x['carried']}


async def months():
    async with read() as c:
        return {'rows': await fetch(c, select(T.months.c.id, T.months.c.label, T.months.c.closed_at, T.months.c.closed_by,
                                              T.months.c.summary).order_by(T.months.c.id.desc()))}


async def month(mid):
    async with read() as c:
        r = await fetch(c, select(T.months).where(T.months.c.id == mid))
        return r[0] if r else None


async def overview():
    s = await snap()
    cyc = await cycle()
    rows = [item_row(s, i) for i in s.order]
    fg = {_id(r['item_id']): r for r in s.fg_short()}
    for r in rows:
        f = fg[r['id']]
        r['material'] = {'to_start': f['to_start'], 'can_start': f['can_start'], 'blocked': f['blocked'],
                         'short': f['short'][:20], 'short_count': len(f['short'])}
    plan = sum(r['plan'] for r in rows if not r['carried'])
    shipped = sum(r['dispatched'] for r in rows)
    to_start = sum(r['material']['to_start'] for r in rows)
    can_start = sum(r['material']['can_start'] for r in rows)
    inputs = cyc.get('inputs', {})
    return {
        'started': cyc.get('started', False), 'inputs': inputs, 'plan_sent_at': cyc.get('plan_sent_at'),
        'carried_from': cyc.get('carried_from'),
        'coverage_at_import': cyc.get('coverage_at_import'),
        'live': {'planned': plan, 'produced': sum(r['produced'] for r in rows if not r['carried']), 'in_process': sum(r['in_process'] for r in rows),
                 'dispatched': shipped, 'balance': max(0, plan - shipped), 'complete_pct': min(100, round(shipped / plan * 100)) if plan else 0,
                 'to_start': to_start, 'can_start': can_start, 'blocked': max(0, to_start - can_start), 'lines': len(rows)},
        'items': rows,
    }


async def plan_table():
    s = await snap()
    cyc = await cycle()
    async with read() as c:
        bal = await po_balances(c)
    return {'items': [{**item_row(s, i), 'po_balance': bal.get(i)} for i in s.order], 'plan_sent_at': cyc.get('plan_sent_at')}


async def fg_shortage(with_transit=False):
    s = await snap()
    out = []
    for r in s.fg_short(with_transit):
        x = s.items[r['item_id']]
        out.append({**{k: v for k, v in r.items() if k != 'item_id'}, 'id': _id(r['item_id']), 'sku': x['sku'],
                    'name': x['name'], 'po': x['po'], 'channel': x['channel']})
    short = [r for r in out if r['blocked'] > 0]
    keys = {(r['plant'], c['key']) for r in short for c in r['short']}
    return {'kpis': {'fgs_short': len(short), 'fgs_open': len([r for r in out if r['to_start'] > 0]),
                     'blocked': sum(r['blocked'] for r in short), 'can_start': sum(r['can_start'] for r in out),
                     'components_short': len(keys)}, 'rows': out}


async def materials(use_draft=False):
    s = await snap()
    return {'rows': s.material_rows(use_draft)}


async def requests():
    async with read() as c:
        return {'rows': await fetch(c, select(T.requests).order_by(T.requests.c.id.desc()))}


async def lots():
    s = await snap()
    out = []
    for l in sorted(s.lots, key=lambda l: l['eta']):
        x = s.items.get(l['item_id'])
        if not x:
            continue
        out.append({'no': l['no'], 'item_id': _id(l['item_id']), 'sku': x['sku'], 'name': x['name'], 'plant': l['plant'],
                    'qty': l['qty'], 'stage': l['stage'], 'stage_name': STAGES[l['stage']], 'eta': l['eta'],
                    'received': l['received'], 'to_return': to_return(l), 'ready': l['qty'] - to_return(l) if l['stage'] == 3 else 0,
                    'goes_to': x['po'] or 'DMS open pool', 'owner': (x['channel'] + ' · ' + x['po']) if x['po'] else 'Open pool'})
    return {'stages': STAGES, 'rows': out}


async def finished_goods():
    s = await snap()
    rows = [item_row(s, i) for i in s.order]
    return {'kpis': {'open': sum(r['open'] for r in rows), 'held': sum(r['held'] for r in rows),
                     'reserved': sum(r['reserved'] for r in rows), 'to_ship': sum(r['to_ship'] for r in rows),
                     'packed': sum(r['packed'] - r['returning'] for r in rows),
                     'returning': sum(r['returning'] for r in rows)}, 'items': rows}


async def bookings():
    s = await snap()
    async with read() as c:  # every month's bookings, not only the live ones
        bs = await fetch(c, select(T.bookings).order_by(T.bookings.c.id.desc()))
    out = []
    for b in bs:
        x = s.items.get(b['item_id'], {})
        out.append({'no': b['no'], 'item_id': _id(b['item_id']), 'sku': b['sku'], 'name': x.get('name') or b['name'] or '',
                    'customer': b['customer'], 'source': b['source'], 'type': b['type'], 'qty': b['qty'],
                    'allocated': b['allocated'], 'sent': b.get('sent', 0), 'state': b['state'],
                    'expires_at': b.get('expires_at'), 'created_at': b['created_at'], 'distributor': b.get('distributor')})
    return {'rows': out}


async def orders():
    async with read() as c:
        rs = await fetch(c, select(T.orders).order_by(T.orders.c.id.desc()))
    return {'rows': [{k: v for k, v in o.items() if k not in ('id', 'lines', 'ref')} for o in rs]}


async def dms_stock():
    s = await snap()
    st = await settings()
    meta = await sync_meta()
    skus = [] if not st['sync_on'] else [k for k in s.dms_skus() if k['sku'] not in st['hidden_skus']]
    return {'version': meta.get('v', 0), 'at': meta.get('at'), 'sync_on': st['sync_on'], 'min_order': st['min_order'], 'skus': skus}


async def dms_link():
    s = await snap()
    st = await settings()
    meta = await sync_meta()
    orders_by = {}
    for o in s.orders:
        if o['status'] != 'Cancelled':
            orders_by[o['sku']] = orders_by.get(o['sku'], 0) + o['qty']
    skus = [{**k, 'on_sale': k['sku'] not in st['hidden_skus'], 'orders': orders_by.get(k['sku'], 0)} for k in s.dms_skus()]
    return {'settings': st, 'version': meta.get('v', 0), 'at': meta.get('at'), 'skus': skus}


async def dashboard():
    s = await snap()
    rows = [item_row(s, i) for i in s.order]
    plants = []
    for p in ('B15', 'Cosmus'):
        r = [x for x in rows if x['plant'] == p]
        mine = [x for x in r if not x['carried']]
        plants.append({'plant': p, 'plan': sum(x['plan'] for x in mine), 'produced': sum(x['produced'] for x in mine),
                       'packed': sum(x['packed'] for x in r), 'in_production': sum(x['in_process'] - x['packed'] for x in r),
                       'dispatched': sum(x['dispatched'] for x in r)})
    alerts = []
    mats = s.material_rows()
    for p in ('B15', 'Cosmus'):
        sh = [m for m in mats if m['plant'] == p and m['status'] == 'Short']
        if sh:
            alerts.append({'level': 'bad', 'title': f'{p} is short of {len(sh)} component{"s" if len(sh) > 1 else ""} for the rest of the plan',
                           'detail': ', '.join(m['name'] for m in sh[:4]) + (f' and {len(sh) - 4} more' if len(sh) > 4 else ''), 'go': '/planning/materials'})
    waiting = [r for r in s.requests if r['status'] == 'Requested']
    if waiting:
        alerts.append({'level': 'warn', 'title': f'{len(waiting)} material request{"s" if len(waiting) > 1 else ""} waiting for the warehouse',
                       'detail': ', '.join(r['no'] for r in waiting[:5]), 'go': '/warehouse/inward'})
    proc = [o for o in s.orders if o['status'] == 'Processing']
    if proc:
        alerts.append({'level': 'warn', 'title': f'{len(proc)} distributor order{"s" if len(proc) > 1 else ""} to dispatch',
                       'detail': f'{sum(o["qty"] for o in proc)} packs ordered on the DMS', 'go': '/warehouse/dispatch'})
    import datetime as _dt
    today = _dt.date.today().isoformat()
    late = [l for l in s.lots if l['stage'] < 3 and l['eta'] < today]
    if late:
        alerts.append({'level': 'bad', 'title': f'{len(late)} batch{"es" if len(late) > 1 else ""} overdue',
                       'detail': ', '.join(l['no'] for l in late[:5]), 'go': '/production/wip'})
    back = [l for l in s.lots if to_return(l)]
    if back:
        alerts.append({'level': 'warn', 'title': f'{sum(to_return(l) for l in back)} finished packs still at {" and ".join(sorted({l["plant"] for l in back}))}',
                       'detail': f'Receive them at {HOME} to put them on sale: ' + ', '.join(l['no'] for l in back[:5]), 'go': '/warehouse/inward'})
    packed = [l for l in s.lots if l['stage'] == 3 and l['qty'] > to_return(l)]
    if packed:
        alerts.append({'level': 'warn', 'title': f'{len(packed)} packed batch{"es" if len(packed) > 1 else ""} waiting for barcode',
                       'detail': f'{sum(l["qty"] - to_return(l) for l in packed)} packs', 'go': '/production/release'})
    st = await settings()
    if not st['sync_on']:
        alerts.append({'level': 'bad', 'title': 'DMS sync is paused', 'detail': 'Distributors cannot order or book luggage', 'go': '/admin/settings'})
    norate = [k['sku'] for k in s.dms_skus() if not k['orderable'] and k['open'] and k['sku'] not in st['hidden_skus']]
    if norate:
        alerts.append({'level': 'bad', 'title': f'{len(norate)} SKU{"s" if len(norate) > 1 else ""} in stock without one clear rate',
                       'detail': 'Distributors cannot order until Planning sets one rate: ' + ', '.join(norate[:5]), 'go': '/planning/plan'})
    # this month's plan and production leave out stock carried over from last month
    plan = sum(x['plan'] for x in rows if not x['carried'])
    shipped = sum(x['dispatched'] for x in rows)
    async with read() as c:
        activity = await fetch(c, select(T.activity).order_by(T.activity.c.id.desc()).limit(8))
    return {'kpis': {'plan': plan, 'produced': sum(x['produced'] for x in rows if not x['carried']), 'dispatched': shipped,
                     'complete_pct': min(100, round(shipped / plan * 100)) if plan else 0,
                     'open_value': sum(x['open'] * (x['rate'] or 0) for x in rows),
                     'dms_orders': sum(o['qty'] for o in s.orders if o['status'] != 'Cancelled'), 'alerts': len(alerts)},
            'plants': plants, 'alerts': alerts,
            'activity': activity}


async def activity(team=None, limit=200):
    st = select(T.activity).order_by(T.activity.c.id.desc()).limit(limit)
    if team and team != 'All':
        st = st.where(T.activity.c.team == team)
    async with read() as c:
        return {'rows': await fetch(c, st)}
