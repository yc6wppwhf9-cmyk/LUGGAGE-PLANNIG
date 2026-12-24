"""Every change to the workspace. Each public function is one database transaction: it checks
the rule, writes the change and one line of activity, or changes nothing at all."""
from datetime import timedelta
from math import isfinite

from sqlalchemy import delete, func, insert, select, update

from . import db as T
from .config import HOME, JOB_WORKERS
from .db import get_meta, log as _log, next_no, next_nos, one, read, rows, set_meta, tx
from .engine import STAGES, Snapshot, coverage_at_import, dms_rates, explode, group_plan, po_balance, po_history, rnd, to_return
from .errors import Forbidden, NotFound, UserError
from .parsing import norm, tidy

TEAM = {'admin': 'Admin', 'planning': 'Planning', 'warehouse': 'Warehouse', 'production': 'Production',
        'sales': 'Sales', 'viewer': 'Viewer'}
DEFAULT_SETTINGS = {'hold_hours': 48, 'sync_on': True, 'min_order': 5, 'hidden_skus': []}
DMS = 'Distributor portal'


def check(ok, msg):
    if not ok:
        raise UserError(msg)


def at_plant(user, plant):
    """Warehouse and Production people set to one plant change only that plant. Planning and Sales work
    across both: one plan file and one open pool cover the two plants. Finished goods are all at HOME."""
    if user['role'] in ('warehouse', 'production') and user['plant'] not in ('Both', plant):
        raise Forbidden(f'You work at {user["plant"]}; this is {plant} stock.')


def whole(q, hi, lo=1, what='Quantity'):
    try:
        f = float(q)
    except (TypeError, ValueError):
        raise UserError(f'{what} must be a whole number.')
    check(f.is_integer(), f'{what} must be a whole number.')
    check(hi >= lo, 'Nothing available.')
    check(lo <= f <= hi, f'{what} must be between {lo} and {hi}.')
    return int(f)


def amount(q, hi=1e9, lo=0.0, what='Quantity'):
    try:
        f = float(q)
    except (TypeError, ValueError):
        raise UserError(f'{what} must be a number.')
    check(f == f and lo <= f <= hi and (lo > 0 or f >= 0), f'{what} must be between {lo:g} and {hi:g}.')
    check(not (lo > 0 and f <= 0), f'{what} must be above 0.')
    return rnd(f)


async def log(c, user, msg):
    if isinstance(user, dict):
        await _log(c, user['name'], TEAM.get(user['role'], user['role']), msg)
    else:
        await _log(c, user, user, msg)


async def settings(c):
    return {**DEFAULT_SETTINGS, **(await get_meta(c, 'settings', {}))}


async def cycle(c):
    return await get_meta(c, 'cycle', {'started': False, 'inputs': {}})


async def update_cycle(c, **changes):
    cy = await cycle(c)
    for k, v in changes.items():
        if k.startswith('inputs.'):
            cy.setdefault('inputs', {})[k[7:]] = v
        else:
            cy[k] = v
    await set_meta(c, 'cycle', cy)


async def mark_started(c, *lines):
    """Lock the month's inputs. Work on lines carried from an earlier month (pass them) does not count,
    and neither does anything before this month's plan is loaded: otherwise a DMS order for last month's
    stock would stop Planning loading the new files."""
    if lines and all(x['carried'] for x in lines):
        return
    if await one(c, select(T.items.c.id).where(~T.items.c.carried).limit(1)):
        await update_cycle(c, started=True)


async def stock_moved(c, plant):
    """Material has reached the plant since its opening stock, so its next stock file is a count and must
    not clear what the file leaves out. The BOM and plan files stay open: only the plan's own work locks them."""
    if await one(c, select(T.items.c.id).where(~T.items.c.carried).limit(1)):
        moved = (await cycle(c)).get('stock_moved', [])
        if plant not in moved:
            await update_cycle(c, stock_moved=[*moved, plant])


async def po_balances(c):
    """How this month's PO lines stand against what earlier months already sent."""
    its = await rows(c, select(T.items).where(T.items.c.po != ''))
    if not its:
        return {}
    past = await rows(c, select(T.months.c.data['lines'].label('lines')).order_by(T.months.c.id))
    return po_balance(its, po_history([m['lines'] for m in past]))


async def _over_po(c):
    """One line of text per PO and FG planned beyond what is left on the PO."""
    bal = await po_balances(c)
    if not any(b['over'] for b in bal.values()):
        return []
    its = await rows(c, select(T.items).where(T.items.c.id.in_(bal)).order_by(T.items.c.priority))
    return list(dict.fromkeys(f'{x["po"]} {x["sku"]}: {bal[x["id"]]["left"]} left, plan is {bal[x["id"]]["over"]} over'
                              for x in its if bal[x['id']]['over']))


def _some(texts, n=3):
    return '; '.join(texts[:n]) + (f' and {len(texts) - n} more' if len(texts) > n else '')


def _ids(rs):
    for r in rs:
        r['_id'] = r['id']
    return rs


async def snapshot(c):
    return Snapshot(_ids(await rows(c, select(T.items))), await rows(c, select(T.lots)),
                    # closed months' bookings have no line and their orders no lines: history, not stock
                    _ids(await rows(c, select(T.bookings).where(T.bookings.c.item_id.is_not(None)))),
                    await rows(c, select(T.orders).where(func.jsonb_array_length(T.orders.c.lines) > 0)),
                    await rows(c, select(T.materials)), await rows(c, select(T.requests)))


def stamp():
    return T.now().isoformat()


# ------------------------------------------------------------------ inputs

async def _components(c):
    m = await get_meta(c, 'components', {})
    return m.get('list', []), m.get('names', {})


async def _ensure_materials(c):
    """Every component a plant's plan uses gets a material row, even at zero stock."""
    comps, _ = await _components(c)
    byk = {x['key']: x for x in comps}
    have = {(m['plant'], m['key']) for m in await rows(c, select(T.materials.c.plant, T.materials.c.key))}
    new = []
    for x in await rows(c, select(T.items.c.plant, T.items.c.bom)):
        for b in x['bom']:
            k = (x['plant'], b['key'])
            if k in have:
                continue
            have.add(k)
            info = byk.get(b['key'], {'code': b['key'], 'name': b['key']})
            new.append({'plant': x['plant'], 'key': b['key'], 'code': info['code'], 'name': info['name'], 'unit': '',
                        'on_hand': 0, 'in_transit': 0})
    if new:
        await c.execute(insert(T.materials), new)


async def _clear_plan(c):
    """Remove this month's plan lines and what hangs off them. Lines carried over from last month stay.
    Before the month starts, orders can only belong to carried lines, so they stay too. Material requests
    also stay: they count towards what the new plan needs."""
    mine = select(T.items.c.id).where(T.items.c.carried.is_(False))
    await c.execute(delete(T.lots).where(T.lots.c.item_id.in_(mine)))
    await c.execute(delete(T.bookings).where(T.bookings.c.item_id.in_(mine)))
    await c.execute(delete(T.plan_rows))
    await c.execute(delete(T.items).where(T.items.c.carried.is_(False)))


async def upload_bom(rows_in, summary, filename, user):
    async with tx() as c:
        check(not (await cycle(c)).get('started'), 'Work has started on this month. An admin must close the month before you load a new BOM.')
        boms, info, subs = explode(rows_in)
        comps, names = {}, {}
        for lst in boms.values():
            for x in lst:
                comps.setdefault(x['key'], {'key': x['key'], 'code': x['code'], 'name': x['name']})
                names[norm(x['name'])] = x['key']
        # keep the names of components that carried lines and existing stock still use
        for x in (await _components(c))[0]:
            comps.setdefault(x['key'], x)
            names.setdefault(norm(x['name']), x['key'])
        n_comps = len({x['key'] for lst in boms.values() for x in lst})
        await c.execute(delete(T.bom_rows))
        await c.execute(delete(T.boms))
        if rows_in:
            await c.execute(insert(T.bom_rows), [dict(r) for r in rows_in])
            await c.execute(insert(T.boms), [{'fg_key': k, 'sku': info[k]['sku'], 'name': info[k]['name'], 'comps': v,
                                              'sub_assembly': k in subs} for k, v in boms.items()])
        await set_meta(c, 'components', {'list': list(comps.values()), 'names': names})
        await _clear_plan(c)  # a new BOM changes what the plan needs: load the plan again
        cy = await cycle(c)
        cy.setdefault('inputs', {}).pop('plan', None)
        cy['inputs']['bom'] = {'file': filename, 'rows': len(rows_in), 'at': stamp(), 'by': user['name']}
        cy.pop('coverage_at_import', None)
        await set_meta(c, 'cycle', cy)
        msg = f'Bill of materials loaded · {summary}'
        await log(c, user, msg)
        return {'message': msg, 'finished_goods': len(boms), 'components': n_comps}


def _stock_key(r, names):
    return norm(r['code']) if r['code'] else names.get(norm(r['component']), norm(r['component']))


async def upload_stock(plant, rows_in, summary, filename, user):
    at_plant(user, plant)
    async with tx() as c:
        cy = await cycle(c)
        _, names = await _components(c)
        started = cy.get('started')
        if not started and plant not in cy.get('stock_moved', []):
            # before the month starts the file is the plant's opening stock. Material already in
            # transit (carried over from last month) stays in transit.
            have = {m['key']: m for m in await rows(c, select(T.materials).where(T.materials.c.plant == plant))}
            await c.execute(update(T.materials).where(T.materials.c.plant == plant).values(on_hand=0))
            new, seen = [], set()
            for r in rows_in:
                k = _stock_key(r, names)
                if k in seen:
                    continue
                seen.add(k)
                vals = {'code': r['code'], 'name': r['component'], 'unit': r['unit'], 'on_hand': r['qty']}
                if k in have:
                    await c.execute(update(T.materials).where(T.materials.c.id == have[k]['id']).values(**vals))
                else:
                    new.append({'plant': plant, 'key': k, 'in_transit': 0, **vals})
            if new:
                await c.execute(insert(T.materials), new)
            await _ensure_materials(c)
            msg = f'{plant} opening stock loaded · {summary}'
        else:
            # a stock count during the month sets on-hand for what was counted
            changed, unknown = 0, []
            for r in rows_in:
                k = _stock_key(r, names)
                m = await one(c, select(T.materials).where(T.materials.c.plant == plant, T.materials.c.key == k))
                if not m and not started:  # the BOM or plan may still change, so keep components it does not use yet
                    await c.execute(insert(T.materials).values(plant=plant, key=k, code=r['code'], name=r['component'],
                                                               unit=r['unit'], on_hand=r['qty'], in_transit=0))
                    changed += 1
                    continue
                if not m:
                    unknown.append(r['code'] or r['component'])
                    continue
                check(not r['unit'] or not m['unit'] or norm(m['unit']) == norm(r['unit']),
                      f'{plant} · {m["name"]} is counted in {m["unit"]}, not {r["unit"]}.')
                vals = {'on_hand': r['qty']}
                if not m['unit'] and r['unit']:
                    vals['unit'] = r['unit']
                changed += m['on_hand'] != r['qty']
                await c.execute(update(T.materials).where(T.materials.c.id == m['id']).values(**vals))
            msg = f'{plant} stock count uploaded · {len(rows_in)} rows · {changed} changed'
            if unknown:
                msg += f' · not used by the plan, skipped: {", ".join(unknown[:3])}' + (
                    f' and {len(unknown) - 3} more' if len(unknown) > 3 else '')
        await update_cycle(c, **{f'inputs.stock_{plant}': {'file': filename, 'rows': len(rows_in), 'at': stamp(), 'by': user['name']}})
        await log(c, user, msg)
        return {'message': msg}


async def upload_plan(rows_in, summary, filename, user):
    async with tx() as c:
        check(not (await cycle(c)).get('started'), 'Work has started on this month. An admin must close the month before you load a new plan.')
        bl = await rows(c, select(T.boms))
        check(bl, 'Load the bill of materials first.')
        boms = {b['fg_key']: b['comps'] for b in bl}
        info = {b['fg_key']: {'sku': b['sku'], 'name': b['name']} for b in bl}
        its = group_plan(rows_in, boms, info)
        await _clear_plan(c)
        await c.execute(insert(T.items), its)
        await c.execute(insert(T.plan_rows), [dict(r) for r in rows_in])
        await _ensure_materials(c)
        stock = {}
        for m in await rows(c, select(T.materials)):
            stock.setdefault(m['plant'], {})[m['key']] = m['on_hand']
        cov = coverage_at_import(rows_in, boms, stock)
        # a new plan is a draft: Production works to it only once Planning sends it
        await update_cycle(c, **{'inputs.plan': {'file': filename, 'rows': len(rows_in), 'at': stamp(), 'by': user['name']},
                                 'coverage_at_import': cov, 'plan_sent_at': None})
        msg = f'Production plan loaded · {summary} · send it to Production when ready'
        over = await _over_po(c)
        if over:
            msg += f' · above what is left on the PO, please check: {_some(over)}'
        await log(c, user, msg)
        return {'message': msg, 'lines': len(its), 'po_over': over, **cov}


def _plain(v):
    """Dates to text, so a record can be stored as JSON."""
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    return v.isoformat() if hasattr(v, 'isoformat') else v


async def close_month(label, user):
    """Archive the month, then carry over everything still in flight so nothing is lost:
    material stock and transit, batches in progress, unsold and reserved packs, active holds and
    bookings, processing DMS orders and open material requests. The BOM stays loaded."""
    async with tx() as c:
        s = await snapshot(c)
        cy = await cycle(c)
        label = (label or '').strip()[:40] or T.now().strftime('%Y-%m')
        lines = []
        for i in s.order:
            x = s.items[i]
            lines.append({'priority': x['priority'], 'plant': x['plant'], 'sku': x['sku'], 'name': x['name'],
                          'channel': x['channel'], 'po': x['po'], 'rate': x['rate'], 'carried_in': x['carried'],
                          'plan': x['plan'], 'ordered': x['ordered'], 'produced': x['released'], 'in_process': s.work(i), 'scrapped': x['scrapped'],
                          'open': x['open'], 'reserved': x['reserved'], 'held': s.held(i), 'to_ship': s.to_ship(i),
                          'dispatched': s.shipped(i)})
        this_month = [l for l in lines if not l['carried_in']]
        summary = {'lines': len(this_month), 'planned': sum(l['plan'] for l in this_month),
                   'produced': sum(l['produced'] for l in lines), 'dispatched': sum(l['dispatched'] for l in lines),
                   'scrapped': sum(l['scrapped'] for l in lines),
                   'orders': len([o for o in s.orders if o['status'] == 'Dispatched'])}
        data = _plain({'lines': lines, 'lots': s.lots, 'bookings': list(s.bookings), 'orders': s.orders,
                       'requests': s.requests, 'materials': list(s.mat.values()), 'cycle': cy})
        for r in data['bookings']:
            r.pop('_id', None)

        # finished orders and bookings stay as history, off the plan: distributors still see them, and a
        # late DMS retry still finds its reference instead of ordering again
        await c.execute(update(T.bookings).where(T.bookings.c.state != 'Active').values(item_id=None))
        await c.execute(update(T.orders).where(T.orders.c.status != 'Processing').values(lines=[]))

        # carry over: each line keeps only what is still physically here or still being made
        active = {b['item_id'] for b in s.bookings if b['state'] == 'Active'}
        kept, packs, wip = 0, 0, 0
        unstarted = sum(max(0, s.left(i)) for i in s.order)
        for n, i in enumerate(s.order):
            x = s.items[i]
            work = s.work(i)
            fg = x['reserved'] if x['po'] else x['open'] + s.held(i) + s.to_ship(i)
            if not fg and not work and i not in active:
                await c.execute(delete(T.items).where(T.items.c.id == i))
                continue
            kept, packs, wip = kept + 1, packs + fg, wip + work
            await c.execute(update(T.items).where(T.items.c.id == i).values(
                priority=n - 100000, carried=True, plan=fg + work, draft=fg + work, released=fg, dispatched=0, scrapped=0,
                ordered=fg + work if x['po'] else 0,
                channel=x['channel'] if x['carried'] else f'{x["channel"]} · from {label}'))
        await c.execute(update(T.bookings).where(T.bookings.c.state == 'Active').values(qty=T.bookings.c.qty - T.bookings.c.sent, sent=0))
        await c.execute(delete(T.requests).where(T.requests.c.status.in_(['Received', 'Cancelled'])))
        await c.execute(delete(T.plan_rows))

        await c.execute(insert(T.months).values(label=label, closed_at=T.now(), closed_by=user['name'],
                                                summary=summary, data=data))
        inputs = {k: v for k, v in cy.get('inputs', {}).items() if k == 'bom'}
        await set_meta(c, 'cycle', {'started': False, 'inputs': inputs, 'plan_sent_at': None, 'carried_from': label})
        msg = (f'Month {label} closed and archived · carried over {packs} finished packs and {wip} packs in production '
               f'on {kept} lines, plus plant stock. Load the plan for the new month.')
        if unstarted:
            msg += f' {unstarted} packs were never started: add any still needed to the new plan.'
        await log(c, user, msg)
        return {'message': msg, 'label': label, 'carried_lines': kept, 'carried_packs': packs, 'carried_wip': wip,
                'not_started': unstarted}


# ------------------------------------------------------------------ plan

async def _item(c, item_id):
    try:
        item_id = int(item_id)
    except (TypeError, ValueError):
        raise NotFound('Plan line not found.')
    x = await one(c, select(T.items).where(T.items.c.id == item_id))
    if not x:
        raise NotFound('Plan line not found.')
    x['_id'] = x['id']
    return x


async def set_draft(item_id, qty, user):
    async with tx() as c:
        s = await snapshot(c)
        x = await _item(c, item_id)
        check(not x['carried'], 'This line was carried over from last month. It holds that stock and work, so it has no plan to change.')
        started = x['plan'] - s.left(x['id'])
        q = whole(qty, x['ordered'] if x['po'] else 100000, max(1, started), 'Monthly plan')
        await c.execute(update(T.items).where(T.items.c.id == x['id']).values(draft=q))
        await log(c, user, f'Draft plan for {x["sku"]} set to {q}')
        return {'message': f'Draft plan updated for {x["sku"]}'}


async def set_rate(item_id, rate, user):
    """The DMS sells a SKU at one rate, so an open-pool rate applies to all its open-pool lines."""
    async with tx() as c:
        x = await _item(c, item_id)
        r = amount(rate, 1e7, 0.01, 'Rate')
        same = (T.items.c.sku == x['sku']) & (T.items.c.po == '')
        await c.execute(update(T.items).where(T.items.c.id == x['id'] if x['po'] else same).values(rate=r))
        msg = f'Rate for {x["sku"]}' + (f' on {x["po"]}' if x['po'] else '') + f' set to {r:.10g}'
        await log(c, user, msg)
        return {'message': msg}


async def send_plan(user):
    async with tx() as c:
        s = await snapshot(c)
        check(any(not s.items[i]['carried'] for i in s.order), 'Load the production plan first.')
        for i in s.order:
            x = s.items[i]
            check(x['draft'] >= x['plan'] - s.left(i), f'The draft for {x["sku"]} is below work already started.')
        for i in s.order:
            await c.execute(update(T.items).where(T.items.c.id == i).values(plan=s.items[i]['draft']))
        await update_cycle(c, plan_sent_at=stamp())
        await mark_started(c)
        over = await _over_po(c)
        await log(c, user, 'Monthly plan sent to Production' + (f' · above what is left on the PO: {_some(over)}' if over else ''))
        return {'message': 'Monthly plan sent to Production'}


# ------------------------------------------------------------------ material

async def _material(c, plant, key):
    m = await one(c, select(T.materials).where(T.materials.c.plant == plant, T.materials.c.key == key))
    if not m:
        raise NotFound('Component not found at this plant.')
    return m


async def request_material(plant, key, qty, user):
    async with tx() as c:
        m = await _material(c, plant, key)
        q = amount(qty, 1e9, 1e-9)
        no = await next_no(c, 'request', 'MR-')
        await c.execute(insert(T.requests).values(no=no, plant=plant, key=key, name=m['name'], unit=m['unit'] or '', qty=q,
                                                  status='Requested', raised_at=T.now(), raised_by=user['name'], received=0))
        await log(c, user, f'{no} raised · {q:g} {m["unit"] or ""} {m["name"]} for {plant}')
        return {'message': f'{no} sent to the warehouse', 'no': no}


async def request_short(wanted, use_draft, user):
    """Request everything still short among these (plant, key) components. The quantity is worked out here,
    under the lock, so two people pressing at once never ask twice."""
    async with tx() as c:
        s = await snapshot(c)
        wanted = set(wanted)
        short = [m for m in s.material_rows(use_draft) if m['short'] > 0 and (m['plant'], m['key']) in wanted]
        check(short, 'None of these components is short any more.')
        nos = await next_nos(c, 'request', 'MR-', len(short))
        await c.execute(insert(T.requests), [
            {'no': no, 'plant': m['plant'], 'key': m['key'], 'name': m['name'], 'unit': m['unit'] or '', 'qty': m['short'],
             'status': 'Requested', 'raised_at': T.now(), 'raised_by': user['name'], 'received': 0} for no, m in zip(nos, short)])
        msg = f'{_plural(len(nos), "request")} sent to the warehouse · {nos[0]}' + (f' to {nos[-1]}' if len(nos) > 1 else '')
        await log(c, user, msg)
        return {'message': msg, 'nos': nos}


async def _request(c, no):
    r = await one(c, select(T.requests).where(T.requests.c.no == no))
    if not r:
        raise NotFound('Request not found.')
    return r


async def cancel_request(no, user):
    async with tx() as c:
        r = await _request(c, no)
        check(r['status'] == 'Requested', 'Only requests the warehouse has not shipped can be cancelled.')
        await c.execute(update(T.requests).where(T.requests.c.id == r['id']).values(status='Cancelled'))
        await log(c, user, f'{no} cancelled')
        return {'message': f'{no} cancelled'}


async def ship_request(no, user):
    async with tx() as c:
        r = await _request(c, no)
        at_plant(user, r['plant'])
        check(r['status'] == 'Requested', 'This request was already updated.')
        await c.execute(update(T.requests).where(T.requests.c.id == r['id']).values(status='In transit', shipped_at=T.now()))
        await c.execute(update(T.materials).where(T.materials.c.plant == r['plant'], T.materials.c.key == r['key'])
                        .values(in_transit=T.materials.c.in_transit + r['qty']))
        await log(c, user, f'{no} in transit to {r["plant"]}')
        return {'message': f'{no} in transit to {r["plant"]}'}


async def receive_request(no, qty, user):
    async with tx() as c:
        r = await _request(c, no)
        at_plant(user, r['plant'])
        check(r['status'] == 'In transit', 'This request is not in transit.')
        q = amount(qty, r['qty'], 0, 'Accepted quantity')
        m = await _material(c, r['plant'], r['key'])
        await c.execute(update(T.materials).where(T.materials.c.id == m['id']).values(
            in_transit=max(0, rnd(m['in_transit'] - r['qty'])), on_hand=rnd(m['on_hand'] + q)))
        await c.execute(update(T.requests).where(T.requests.c.id == r['id']).values(status='Received', received=q, received_at=T.now()))
        await stock_moved(c, r['plant'])
        await log(c, user, f'{no} received at {r["plant"]} · {q:g} of {r["qty"]:g} {r["unit"]} accepted')
        return {'message': f'{no} received · {q:g} accepted'}


async def unplanned_receipt(plant, key, qty, user):
    at_plant(user, plant)
    async with tx() as c:
        m = await _material(c, plant, key)
        q = amount(qty, 1e9, 1e-9)
        await c.execute(update(T.materials).where(T.materials.c.id == m['id']).values(on_hand=rnd(m['on_hand'] + q)))
        await stock_moved(c, plant)
        await log(c, user, f'Unplanned receipt · {q:g} {m["unit"] or ""} {m["name"]} at {plant}')
        return {'message': 'Receipt recorded'}


def _plural(n, word):
    return f'{n} {word}{"" if n == 1 else "s"}'


def default_factor(supplier_unit, unit):
    """How many of our units one supplier unit holds: a pair of wheels is 2 pieces."""
    return 2 if norm(supplier_unit) in ('pair', 'pairs', 'pr') and norm(unit) in ('pcs', 'pc', 'nos', 'no', 'piece', 'pieces') else 1


async def _match_supplier(c, plant, rows_in):
    """Turn supplier-invoice lines into component lines with the saved matches.

    Returns (rows, lines marked 'not a component', None), or, when a description has never been
    matched, a 'needs_match' answer listing those lines and this plant's components to pick from.
    """
    sup = [r for r in rows_in if r.get('supplier')]
    if not sup:
        return rows_in, 0, None
    saved = await get_meta(c, 'supplier_names', {})
    new = [r for r in sup if norm(r['component']) not in saved]
    if new:
        mats = await rows(c, select(T.materials).where(T.materials.c.plant == plant).order_by(T.materials.c.name))
        return rows_in, 0, {
            'needs_match': True, 'plant': plant, 'container': sup[0].get('container', ''),
            'lines': [{'name': r['component'], 'unit': r['unit'], 'qty': r['qty']} for r in new],
            'known': len(sup) - len(new),
            'components': [{'key': m['key'], 'code': m['code'] or '', 'name': m['name'], 'unit': m['unit'] or ''} for m in mats]}
    out, ignored = [r for r in rows_in if not r.get('supplier')], 0
    for r in sup:
        m = saved[norm(r['component'])]
        if not m.get('key'):
            ignored += 1
            continue
        out.append({**r, 'key': m['key'], 'code': '', 'unit': '', 'qty': rnd(r['qty'] * (m.get('factor') or 1))})
    return out, ignored, None


async def supplier_names():
    async with read() as c:
        saved = await get_meta(c, 'supplier_names', {})
        mats = {m['key']: m for m in await rows(c, select(T.materials).order_by(T.materials.c.name))}
    out = [{'name': v.get('name', k), 'key': v.get('key') or '', 'factor': v.get('factor') or 1, 'unit': v.get('unit', ''),
            'component': (mats[v['key']]['name'] if v.get('key') in mats else '')} for k, v in saved.items()]
    comps = [{'key': m['key'], 'code': m['code'] or '', 'name': m['name'], 'unit': m['unit'] or ''} for m in mats.values()]
    return {'rows': sorted(out, key=lambda r: r['name'].lower()), 'components': comps}


async def save_supplier_names(items, user):
    """items: [{name, unit, key ('' = not a component), factor}]; an item with delete=True is forgotten."""
    check(isinstance(items, list) and 0 < len(items) <= 2000, 'Nothing to save.')
    async with tx() as c:
        saved = await get_meta(c, 'supplier_names', {})
        known = {m['key'] for m in await rows(c, select(T.materials.c.key))}
        n = 0
        for it in items:
            name = tidy(it.get('name'))[:200]
            check(name and not any(ch in name for ch in '<>'), 'Check the supplier description.')
            if it.get('delete'):
                saved.pop(norm(name), None)
                n += 1
                continue
            key = str(it.get('key') or '')
            check(not key or key in known, f'Pick a component for "{name}".')
            try:
                f = float(it.get('factor') or 1)
            except (TypeError, ValueError):
                f = 0
            check(isfinite(f) and 0 < f <= 100000, f'The conversion for "{name}" must be a number above 0.')
            saved[norm(name)] = {'name': name, 'unit': tidy(it.get('unit'))[:40], 'key': key or None, 'factor': rnd(f)}
            n += 1
        await set_meta(c, 'supplier_names', saved)
        await log(c, user, f'Supplier invoice names matched: {n}')
        return {'message': f'{_plural(n, "supplier name")} saved'}


async def upload_packing(plant, rows_in, filename, ref, user):
    """A container's packing list: what was really loaded for a plant.

    Each row ships the plant's open requests for that component, oldest first. A request the
    container only partly covers goes in transit with what was loaded, and a new request is
    raised for the rest. Loaded beyond what was requested goes in transit as well. Requests
    for components not on the list stay open for the next container.
    """
    at_plant(user, plant)
    ref = (ref or next((r['container'] for r in rows_in if r.get('container')), '') or filename)[:60]
    check(not any(ch in ref for ch in '<>'), 'Check the container number.')
    async with tx() as c:
        _, names = await _components(c)
        rows_in, ignored, ask = await _match_supplier(c, plant, rows_in)
        if ask:  # new supplier descriptions: nothing changes until each is matched once
            return ask
        lines, unknown, extra, split, keys = [], [], 0, [], set()
        for r in rows_in:
            if r['qty'] <= 0:
                continue
            k = r.get('key') or _stock_key(r, names)
            m = await one(c, select(T.materials).where(T.materials.c.plant == plant, T.materials.c.key == k))
            if not m:
                unknown.append(r['code'] or r['component'])
                continue
            check(not r['unit'] or not m['unit'] or norm(m['unit']) == norm(r['unit']),
                  f'{plant} · {m["name"]} is counted in {m["unit"]}, not {r["unit"]}. Fix the packing list.')
            keys.add(k)
            left = rnd(r['qty'])
            for q in await rows(c, select(T.requests).where(T.requests.c.plant == plant, T.requests.c.key == k,
                                                           T.requests.c.status == 'Requested').order_by(T.requests.c.id)):
                if left <= 0:
                    break
                take = min(left, q['qty'])
                await c.execute(update(T.requests).where(T.requests.c.id == q['id']).values(
                    qty=take, status='In transit', shipped_at=T.now(), container=ref))
                if take < q['qty']:
                    no = await next_no(c, 'request', 'MR-')
                    await c.execute(insert(T.requests).values(
                        no=no, plant=plant, key=k, name=q['name'], unit=q['unit'], qty=rnd(q['qty'] - take), status='Requested',
                        raised_at=T.now(), raised_by=f'Auto · {q["no"]} short on {ref}', received=0))
                    split.append(f'{no} for {rnd(q["qty"] - take):g} {q["unit"]} {q["name"]}')
                left = rnd(left - take)
            if left > 0:  # loaded beyond the open requests: still on its way, so track it
                no = await next_no(c, 'request', 'MR-')
                await c.execute(insert(T.requests).values(
                    no=no, plant=plant, key=k, name=m['name'], unit=m['unit'] or '', qty=left, status='In transit',
                    raised_at=T.now(), raised_by='Packing list · not requested', shipped_at=T.now(), received=0, container=ref))
                extra += 1
            await c.execute(update(T.materials).where(T.materials.c.id == m['id'])
                            .values(in_transit=T.materials.c.in_transit + rnd(r['qty'])))
            lines.append(m['name'])
        check(lines, f'Nothing in this packing list matches {plant} components.' + (
            f' Not found: {", ".join(unknown[:3])}.' if unknown else ''))
        # what the plan can start once this container arrives (stock + everything in transit)
        s = await snapshot(c)
        hit = [r for r in s.fg_short(with_transit=True) if r['plant'] == plant
               and any(b['key'] in keys for b in s.items[r['item_id']]['bom'])]
        msg = f'Container {ref} in transit to {plant} · {_plural(len(lines), "component")}'
        if split:
            msg += f' · short loaded, new request{"s" if len(split) > 1 else ""} raised: {"; ".join(split[:3])}' + (
                f' and {len(split) - 3} more' if len(split) > 3 else '')
        if extra:
            msg += f' · {_plural(extra, "component")} loaded beyond what was requested'
        if unknown:
            msg += f' · not used at {plant}, skipped: {", ".join(unknown[:3])}' + (
                f' and {len(unknown) - 3} more' if len(unknown) > 3 else '')
        if ignored:
            msg += f' · {_plural(ignored, "invoice line")} marked as not a component, skipped'
        if hit:
            msg += (f' · counting this container, the plan lines using it can start '
                    f'{sum(r["can_start"] for r in hit):g} of {sum(r["to_start"] for r in hit):g} packs')
        await log(c, user, msg)
        return {'message': msg, 'container': ref, 'short': split,
                'lines': [{'sku': s.items[r['item_id']]['sku'], 'to_start': r['to_start'], 'can_start': r['can_start']} for r in hit]}


# ------------------------------------------------------------------ production

async def start_lot(item_id, qty, eta, user):
    async with tx() as c:
        check((await cycle(c)).get('plan_sent_at'), 'Planning has not sent the plan to Production yet.')
        s = await snapshot(c)
        x = await _item(c, item_id)
        at_plant(user, x['plant'])
        q = whole(qty, min(s.left(x['id']), s.can(x['id'])), 1, 'Packs to start')
        check(isinstance(eta, str) and len(eta) == 10 and eta[4] == '-', 'Choose a target date.')
        for b in x['bom']:
            use = rnd(b['qty'] * q)
            if use > 0:
                await c.execute(update(T.materials).where(T.materials.c.plant == x['plant'], T.materials.c.key == b['key'])
                                .values(on_hand=T.materials.c.on_hand - use))
        no = await next_no(c, 'lot', 'B-')
        await c.execute(insert(T.lots).values(no=no, item_id=x['id'], qty=q, stage=0, eta=eta, plant=x['plant'], started_at=T.now()))
        await mark_started(c, x)
        await log(c, user, f'{no} started · {q} packs of {x["name"]} at {x["plant"]}')
        return {'message': f'{no} started', 'no': no}


async def _lot(c, no):
    l = await one(c, select(T.lots).where(T.lots.c.no == no))
    if not l:
        raise NotFound('Batch not found.')
    return l


async def move_lot(no, user, qty=None):
    """Move a batch on. With a smaller qty only those packs move, as a new batch; the rest stay where they are."""
    async with tx() as c:
        l = await _lot(c, no)
        at_plant(user, l['plant'])
        check(l['stage'] < 3, 'This batch is already packed.')
        q = l['qty'] if qty is None else whole(qty, l['qty'], 1, 'Packs to move')
        if q < l['qty']:
            await c.execute(update(T.lots).where(T.lots.c.id == l['id']).values(qty=l['qty'] - q))
            new = await next_no(c, 'lot', 'B-')
            await c.execute(insert(T.lots).values(no=new, item_id=l['item_id'], qty=q, stage=l['stage'] + 1, eta=l['eta'],
                                                  plant=l['plant'], started_at=l['started_at']))
            msg = f'{q} packs of {no} moved to {STAGES[l["stage"] + 1]} as {new} · {l["qty"] - q} stay in {STAGES[l["stage"]]}'
            await log(c, user, msg)
            return {'message': msg, 'no': new}
        await c.execute(update(T.lots).where(T.lots.c.id == l['id']).values(stage=l['stage'] + 1))
        await log(c, user, f'{no} moved to {STAGES[l["stage"] + 1]}')
        return {'message': f'{no} moved to {STAGES[l["stage"] + 1]}'}


async def return_lot(no, qty, user):
    """Packs back from the job worker. Only these can be barcoded and go on sale."""
    async with tx() as c:
        l = await _lot(c, no)
        at_plant(user, HOME)
        check(l['plant'] in JOB_WORKERS, f'This batch was made at {l["plant"]}: there is nothing to receive back.')
        check(l['stage'] == 3, 'Only packed batches can be received back.')
        q = whole(qty, to_return(l), 1, 'Packs received')
        await c.execute(update(T.lots).where(T.lots.c.id == l['id']).values(received=l['received'] + q))
        msg = f'{q} packs of {no} received at {HOME} from {l["plant"]}'
        still = to_return(l) - q
        if still:
            msg += f' · {still} still there'
        await log(c, user, msg)
        return {'message': msg}


def _where(lot):
    """Whose batch it is to correct: packed job-work batches are handled at HOME, where they come back to."""
    return HOME if lot['stage'] == 3 else lot['plant']


async def move_lot_back(no, user):
    async with tx() as c:
        l = await _lot(c, no)
        at_plant(user, _where(l))
        check(l['stage'] > 0, 'This batch is at the first stage.')
        check(not l['received'], f'{l["received"]} packs of this batch are already back at {HOME}, so it stays Packed.')
        await c.execute(update(T.lots).where(T.lots.c.id == l['id']).values(stage=l['stage'] - 1))
        await log(c, user, f'{no} moved back to {STAGES[l["stage"] - 1]}')
        return {'message': f'{no} moved back to {STAGES[l["stage"] - 1]}'}


async def cancel_lot(no, qty, scrap, user):
    """Take packs out of a batch. Cancel: they were never made, so their material goes back to plant
    stock. Scrap: the material is lost. Either way the packs are still to make on the plan."""
    async with tx() as c:
        s = await snapshot(c)
        l = await _lot(c, no)
        at_plant(user, _where(l))
        x = await _item(c, l['item_id'])
        hi = l['qty']
        if not x['po']:
            hi = min(hi, s.work(x['id']) - s.queued(x['id']))
            check(hi > 0, f'Distributors have pre-booked the packs in production for {x["sku"]}. '
                          'Release those bookings first.')
        q = whole(qty, hi, 1, 'Packs')
        if q == l['qty']:
            await c.execute(delete(T.lots).where(T.lots.c.id == l['id']))
        else:
            await c.execute(update(T.lots).where(T.lots.c.id == l['id']).values(
                qty=l['qty'] - q, received=min(l['received'], l['qty'] - q)))  # packs not yet back go first
        vals = {}
        if scrap:
            vals['scrapped'] = T.items.c.scrapped + q
        else:
            for b in x['bom']:
                back = rnd(b['qty'] * q)
                if back > 0:
                    await c.execute(update(T.materials).where(T.materials.c.plant == x['plant'], T.materials.c.key == b['key'])
                                    .values(on_hand=T.materials.c.on_hand + back))
        if x['carried']:  # a carried line has no plan of its own: it only shrinks
            vals.update(plan=T.items.c.plan - q, draft=T.items.c.draft - q,
                        **({'ordered': T.items.c.ordered - q} if x['po'] else {}))
        if vals:
            await c.execute(update(T.items).where(T.items.c.id == x['id']).values(**vals))
        what = 'scrapped · material lost' if scrap else 'cancelled · material back in stock'
        await log(c, user, f'{q} packs of {no} ({x["sku"]}) {what}')
        return {'message': f'{q} packs of {no} {"scrapped" if scrap else "cancelled"}'}


async def unbarcode(item_id, qty, user):
    """Undo a barcode: released packs that are still free go back to Packed as a new batch."""
    async with tx() as c:
        at_plant(user, HOME)
        x = await _item(c, item_id)
        free = x['reserved'] if x['po'] else x['open']
        check(free > 0, 'No released packs are free to take back. Packs that are held, ordered or dispatched stay released.')
        q = whole(qty, free, 1, 'Packs')
        col = 'reserved' if x['po'] else 'open'
        await c.execute(update(T.items).where(T.items.c.id == x['id']).values(
            **{'released': T.items.c.released - q, col: T.items.c[col] - q}))
        no = await next_no(c, 'lot', 'B-')
        await c.execute(insert(T.lots).values(no=no, item_id=x['id'], qty=q, stage=3, eta=T.now().date().isoformat(),
                                              plant=x['plant'], started_at=T.now(),
                                              received=q if x['plant'] in JOB_WORKERS else 0))  # they are already here
        await log(c, user, f'Barcode undone · {q} packs of {x["sku"]} back to Packed as {no}')
        return {'message': f'{q} packs back to Packed as {no}', 'no': no}


async def _allocate(c, item_id, q):
    """Released open-pool packs fill waiting incoming bookings first (oldest first); the rest go on sale."""
    bs = await rows(c, select(T.bookings).where(T.bookings.c.item_id == item_id, T.bookings.c.state == 'Active',
                                                T.bookings.c.source == 'Incoming').order_by(T.bookings.c.created_at, T.bookings.c.id))
    for b in bs:
        if not q:
            break
        t = min(q, b['qty'] - b['allocated'] - b['sent'])
        if t > 0:
            await c.execute(update(T.bookings).where(T.bookings.c.id == b['id']).values(allocated=b['allocated'] + t))
            q -= t
    if q:
        await c.execute(update(T.items).where(T.items.c.id == item_id).values(open=T.items.c.open + q))


async def barcode_lot(no, qty, user):
    async with tx() as c:
        l = await _lot(c, no)
        at_plant(user, HOME)
        check(l['stage'] == 3, 'Only packed batches can be barcoded.')
        ready = l['qty'] - to_return(l)
        check(ready, f'Receive these packs back from {l["plant"]} first.')
        q = whole(qty, ready, 1, 'Packs to barcode')
        x = await _item(c, l['item_id'])
        if q == l['qty']:
            await c.execute(delete(T.lots).where(T.lots.c.id == l['id']))
        else:
            await c.execute(update(T.lots).where(T.lots.c.id == l['id']).values(
                qty=l['qty'] - q, received=max(0, l['received'] - q)))
        vals = {'released': T.items.c.released + q}
        if x['po']:
            vals['reserved'] = T.items.c.reserved + q
        await c.execute(update(T.items).where(T.items.c.id == x['id']).values(**vals))
        if not x['po']:
            await _allocate(c, x['id'], q)
        await log(c, user, f'{q} packs barcoded from {no}' + (f' · reserved for {x["po"]}' if x['po'] else ' · on sale on the DMS'))
        return {'message': f'{q} packs released'}


# ------------------------------------------------------------------ sales

async def _reserve(c, item_id, source, kind, customer, qty, dist=None, ref=None):
    s = await snapshot(c)
    x = await _item(c, item_id)
    check(not x['po'], 'Customer PO lines are already reserved for their customer.')
    check(source in ('SOH', 'Incoming') and kind in ('48h hold', 'Booking'), 'Choose stock or incoming, and hold or booking.')
    avail = x['open'] if source == 'SOH' else s.free(x['id'])
    check(avail > 0, 'That stock is no longer available.')
    q = whole(qty, avail, 1, 'Packs')
    customer = (customer or '').strip()
    check(0 < len(customer) <= 80, 'Enter the customer name.')
    st = await settings(c)
    no = await next_no(c, 'booking', 'BK-')
    t = T.now()
    if source == 'SOH':
        await c.execute(update(T.items).where(T.items.c.id == x['id']).values(open=x['open'] - q))
    await c.execute(insert(T.bookings).values(
        no=no, item_id=x['id'], sku=x['sku'], name=x['name'], ref=ref, qty=q, customer=customer, source=source, type=kind,
        allocated=q if source == 'SOH' else 0, sent=0, created_at=t,
        expires_at=t + timedelta(hours=st['hold_hours']) if kind == '48h hold' else None, state='Active', distributor=dist))
    await mark_started(c, x)
    return no, q


async def book(item_id, source, kind, customer, qty, user):
    async with tx() as c:
        no, q = await _reserve(c, item_id, source, kind, customer, qty)
        msg = f'{kind} {no} · {q} packs for {customer.strip()}'
        await log(c, user, msg)
        return {'message': msg, 'no': no}


async def _booking(c, no):
    b = await one(c, select(T.bookings).where(T.bookings.c.no == no))
    if not b:
        raise NotFound('Booking not found.')
    return b


async def _close_hold(c, b, state):
    await c.execute(update(T.bookings).where(T.bookings.c.id == b['id']).values(state=state, allocated=0))
    if b['allocated']:
        await _allocate(c, b['item_id'], b['allocated'])


async def confirm_booking(no, user):
    async with tx() as c:
        b = await _booking(c, no)
        check(b['state'] == 'Active' and b['type'] == '48h hold', 'This hold was already updated.')
        await c.execute(update(T.bookings).where(T.bookings.c.id == b['id']).values(type='Booking', expires_at=None))
        await log(c, user, f'{no} confirmed')
        return {'message': f'{no} confirmed'}


async def release_booking(no, user):
    async with tx() as c:
        b = await _booking(c, no)
        check(b['state'] == 'Active' and b['type'] == '48h hold', 'This hold was already updated.')
        await _close_hold(c, b, 'Released')
        await log(c, user, f'{no} released')
        return {'message': f'{no} released'}


async def _cancel_booking(c, b):
    """Packs not yet sent go back on sale; packs already sent stay sent. Returns what was cancelled."""
    check(b['state'] == 'Active', f'This booking is already {b["state"].lower()}.')
    await _close_hold(c, b, 'Cancelled')
    return b['qty'] - b['sent']


async def cancel_booking(no, user):
    async with tx() as c:
        b = await _booking(c, no)
        n = await _cancel_booking(c, b)
        msg = f'{no} cancelled · {n} packs for {b["customer"]} given up'
        await log(c, user, msg)
        return {'message': msg}


async def expire_holds():
    """Holds past their time go back to stock. Called before every read."""
    async with T.engine.connect() as r:
        due = (await r.execute(select(T.bookings.c.id).where(
            T.bookings.c.state == 'Active', T.bookings.c.type == '48h hold', T.bookings.c.expires_at <= T.now()))).first()
    if not due:
        return
    async with tx() as c:
        for b in await rows(c, select(T.bookings).where(T.bookings.c.state == 'Active', T.bookings.c.type == '48h hold',
                                                        T.bookings.c.expires_at <= T.now())):
            await _close_hold(c, b, 'Expired')
            await _log(c, 'System', 'System', f'{b["no"]} hold expired')


# ------------------------------------------------------------------ dispatch

async def dispatch_po(item_id, qty, user):
    async with tx() as c:
        x = await _item(c, item_id)
        at_plant(user, HOME)
        check(x['po'] and x['reserved'] > 0, 'Nothing reserved to dispatch on this PO.')
        q = whole(qty, x['reserved'], 1, 'Packs to dispatch')
        await c.execute(update(T.items).where(T.items.c.id == x['id']).values(reserved=x['reserved'] - q, dispatched=x['dispatched'] + q))
        await log(c, user, f'{q} packs dispatched against {x["po"]}')
        return {'message': f'{q} packs dispatched against {x["po"]}'}


async def dispatch_booking(no, qty, user):
    async with tx() as c:
        b = await _booking(c, no)
        check(b['state'] == 'Active' and b['type'] == 'Booking' and b['allocated'] > 0,
              'Nothing allocated to dispatch on this booking. Holds must be confirmed first.')
        at_plant(user, HOME)
        q = whole(qty, b['allocated'], 1, 'Packs to dispatch')
        sent = b['sent'] + q
        await c.execute(update(T.bookings).where(T.bookings.c.id == b['id']).values(
            allocated=b['allocated'] - q, sent=sent, state='Dispatched' if sent >= b['qty'] else 'Active'))
        await log(c, user, f'{q} packs dispatched to {b["customer"]} against {no}')
        return {'message': f'{q} packs dispatched against {no}'}


async def ship_order(no, user):
    async with tx() as c:
        o = await one(c, select(T.orders).where(T.orders.c.no == no))
        check(o and o['status'] == 'Processing', 'Order already dispatched or cancelled.')
        at_plant(user, HOME)
        await c.execute(update(T.orders).where(T.orders.c.id == o['id']).values(status='Dispatched', dispatched_at=T.now()))
        await log(c, user, f'DMS order {no} dispatched to {o["distributor"]}')
        return {'message': f'DMS order {no} dispatched'}


# ------------------------------------------------------------------ DMS side

def order_out(o):
    return {'no': o['no'], 'sku': o['sku'], 'name': o['name'], 'qty': o['qty'], 'amount': o['amount'], 'rate': o['rate'],
            'status': o['status'], 'distributor': o['distributor'], 'placed_at': o['placed_at']}


async def dms_order(sku, qty, distributor, ref=None):
    async with tx() as c:
        if ref:
            old = await one(c, select(T.orders).where(T.orders.c.ref == ref))
            if old:  # the DMS retried the same checkout: same answer, no second order
                check(old['sku'] == sku and old['qty'] == qty and old['distributor'] == distributor, 'Order reference already used with different details.')
                return order_out(old)
        st = await settings(c)
        check(st['sync_on'], 'Luggage ordering on the DMS is paused.')
        check(sku not in st['hidden_skus'], 'This SKU is not on sale on the DMS.')
        lines = await rows(c, select(T.items).where(T.items.c.sku == sku, T.items.c.po == '').order_by(T.items.c.priority))
        check(lines, 'This SKU is not in the luggage plan.')
        have = sum(x['open'] for x in lines)
        check(have >= st['min_order'], f'Only {have} packs left, below the minimum order of {st["min_order"]}.')
        q = whole(qty, have, st['min_order'], 'Packs')
        taken, r = [], q
        for x in lines:
            k = min(r, x['open'])
            if k:
                await c.execute(update(T.items).where(T.items.c.id == x['id']).values(open=x['open'] - k))
                taken.append({'item_id': x['id'], 'qty': k})
                r -= k
        no = await next_no(c, 'order', 'ORD-', 10480)
        used = [x for x in lines if x['id'] in {t['item_id'] for t in taken}]
        rates = dms_rates(lines)
        charged = {rates[x['id']] for x in used}
        check(None not in charged, f'No valid rate is set for {sku} yet, so it cannot be ordered.')
        check(len(charged) == 1, f'{sku} has more than one rate in the plan. Planning must set one rate first.')
        rate = charged.pop()
        o = {'no': no, 'ref': ref, 'sku': sku, 'name': lines[0]['name'], 'qty': q, 'rate': rate, 'amount': q * rate,
             'distributor': distributor, 'status': 'Processing', 'placed_at': T.now(), 'lines': taken}
        await c.execute(insert(T.orders).values(**o))
        await mark_started(c, *used)
        await _log(c, distributor, DMS, f'{distributor} ordered {q} packs of {sku} · {no}')
        return order_out(o)


async def dms_cancel(no, distributor=None):
    async with tx() as c:
        o = await one(c, select(T.orders).where(T.orders.c.no == no))
        check(o and (not distributor or o['distributor'] == distributor), 'Order not found.')
        check(o['status'] == 'Processing', 'Only processing orders can be cancelled.')
        await c.execute(update(T.orders).where(T.orders.c.id == o['id']).values(status='Cancelled'))
        for l in o['lines']:
            await _allocate(c, l['item_id'], l['qty'])
        await _log(c, o['distributor'], DMS, f'DMS order {no} cancelled · {o["qty"]} packs back on sale')
        return {'message': f'Order {no} cancelled'}


async def dms_book(sku, qty, distributor, ref=None):
    async with tx() as c:
        if ref:
            old = await rows(c, select(T.bookings).where(T.bookings.c.ref == ref).order_by(T.bookings.c.id))
            if old:  # a retry: same answer, no second booking
                if (old[0]['sku'], sum(b['qty'] for b in old), old[0]['distributor']) != (sku, qty, distributor):
                    raise UserError('Booking reference already used with different details.')
                return {'message': f'{qty} packs pre-booked', 'bookings': [b['no'] for b in old]}
        st = await settings(c)
        check(st['sync_on'], 'Luggage booking on the DMS is paused.')
        check(sku not in st['hidden_skus'], 'This SKU is not on sale on the DMS.')
        s = await snapshot(c)
        ids = [i for i in s.order if s.items[i]['sku'] == sku and not s.items[i]['po'] and s.free(i) > 0]
        q = whole(qty, sum(s.free(i) for i in ids), 1, 'Packs')
        made, r = [], q
        for i in ids:
            k = min(r, s.free(i))
            if k:
                no, _ = await _reserve(c, i, 'Incoming', 'Booking', distributor, k, dist=distributor, ref=ref)
                made.append(no)
                r -= k
            if not r:
                break
        await _log(c, distributor, DMS, f'{distributor} pre-booked {q} packs of {sku} · {", ".join(made)}')
        return {'message': f'{q} packs pre-booked', 'bookings': made}


async def dms_cancel_booking(no, distributor):
    async with tx() as c:
        b = await one(c, select(T.bookings).where(T.bookings.c.no == no))
        check(b and b['distributor'] == distributor, 'Booking not found.')  # never another distributor's, or Sales' own
        n = await _cancel_booking(c, b)
        await _log(c, distributor, DMS, f'{distributor} cancelled pre-booking {no} · {n} packs')
        return {'message': f'Booking {no} cancelled'}


# ------------------------------------------------------------------ admin

async def save_settings(changes, user):
    async with tx() as c:
        st = await settings(c)
        if 'hold_hours' in changes:
            st['hold_hours'] = whole(changes['hold_hours'], 720, 1, 'Hold length')
        if 'min_order' in changes:
            st['min_order'] = whole(changes['min_order'], 1000, 1, 'Minimum order')
        if 'sync_on' in changes:
            st['sync_on'] = bool(changes['sync_on'])
        if 'hidden_skus' in changes:
            st['hidden_skus'] = sorted({str(v) for v in changes['hidden_skus']})[:5000]
        await set_meta(c, 'settings', st)
        await log(c, user, 'Settings changed: ' + ', '.join(k for k in changes if k in DEFAULT_SETTINGS))
        return {'message': 'Settings saved', 'settings': st}
