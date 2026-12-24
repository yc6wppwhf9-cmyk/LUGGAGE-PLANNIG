"""Opening a new month without losing live work, cancelling bookings, and safe DMS calls."""
import asyncio

from sqlalchemy import text

from app import db as T

from .conftest import bom_file, plan_file, stock_file
from .test_flow import consistent, load_month


async def line(api, sku, **match):
    items = (await api.ok('viewer', 'GET', '/api/overview'))['items']
    return next(x for x in items if x['sku'] == sku and all(x[k] == v for k, v in match.items()))


async def make(api, item, qty, barcode=None):
    """Start a batch; barcode this many of it (default all)."""
    no = (await api.ok('production', 'POST', f'/api/plan/{item["id"]}/start', json={'qty': qty, 'eta': '2026-12-30'}))['no']
    for _ in range(3):
        await api.ok('production', 'POST', f'/api/lots/{no}/move')
    n = qty if barcode is None else barcode
    if n:
        await api.ok('production', 'POST', f'/api/lots/{no}/barcode', json={'qty': n})
    return no


async def order(api, **kw):
    return await api.dms('POST', '/api/dms/orders', json={'sku': 'INV1', 'qty': 5, 'distributor': 'A', **kw})


async def prebook(api, **kw):
    return await api.dms('POST', '/api/dms/bookings', json={'sku': 'INV1', 'qty': 5, 'distributor': 'A', **kw})


async def dms_sku(api, sku='INV1'):
    return next(s for s in (await api.dms('GET', '/api/dms/stock')).json()['skus'] if s['sku'] == sku)


async def test_new_month_carries_live_work(api):
    plan = [['B15', 'INV1', 60, 'GT', '', 3000], ['B15', 'INV3', 20, 'Reliance', 'PO-1', 5000], ['Cosmus', 'INV2', 5, 'GT', '', 4000]]
    await load_month(api, plan)
    lot = await make(api, await line(api, 'INV1'), 40, 30)            # 30 released, 10 packed and waiting
    po = await line(api, 'INV3')
    await make(api, po, 12)
    await api.ok('warehouse', 'POST', f'/api/plan/{po["id"]}/dispatch', json={'qty': 4})
    shipped = (await order(api, ref='o1')).json()['no']
    await api.ok('warehouse', 'POST', f'/api/orders/{shipped}/ship')
    waiting = (await order(api, ref='o2', qty=6)).json()['no']
    bk = (await prebook(api, qty=7)).json()['bookings'][0]             # waits for the packed batch
    inv1 = await line(api, 'INV1')
    sale = {'item_id': int(inv1['id']), 'source': 'SOH', 'type': 'Booking', 'customer': 'Mehta', 'qty': 4}
    part = (await api.ok('sales', 'POST', '/api/bookings', json=sale))['no']
    await api.ok('warehouse', 'POST', f'/api/bookings/{part}/dispatch', json={'qty': 1})
    done = (await api.ok('sales', 'POST', '/api/bookings', json={**sale, 'qty': 1}))['no']
    await api.ok('warehouse', 'POST', f'/api/bookings/{done}/dispatch', json={'qty': 1})
    for q in (10, 20):
        await api.ok('planning', 'POST', '/api/requests', json={'plant': 'B15', 'key': 'pp', 'qty': q})
    await api.ok('warehouse', 'POST', '/api/requests/MR-1/ship')

    r = await api.ok('admin', 'POST', '/api/cycle/close', json={})
    assert (r['carried_lines'], r['carried_packs'], r['carried_wip'], r['not_started']) == (2, 14 + 6 + 3 + 8, 10, 20 + 8 + 5)

    ov = await api.ok('viewer', 'GET', '/api/overview')
    consistent(ov, None)
    assert not ov['started'] and {x['sku'] for x in ov['items']} == {'INV1', 'INV3'}
    a = await line(api, 'INV1')
    assert (a['open'], a['to_ship'], a['held'], a['in_process'], a['to_start'], a['dispatched']) == (14, 6, 3, 10, 0, 0)
    b = await line(api, 'INV3')
    assert (b['reserved'], b['dispatched'], b['plan']) == (8, 0, 8)
    hist = {o['no']: o['status'] for o in (await api.dms('GET', '/api/dms/orders?distributor=A')).json()['rows']}
    assert hist == {shipped: 'Dispatched', waiting: 'Processing'}
    states = {x['no']: (x['state'], x['name']) for x in (await api.ok('sales', 'GET', '/api/bookings'))['rows']}
    assert states[done] == ('Dispatched', 'Europa 20"') and states[bk][0] == states[part][0] == 'Active'

    # last month's stock keeps selling, and that does not lock the new month's files
    assert (await order(api, ref='o3')).status_code == 200
    assert (await order(api, ref='o1')).json()['no'] == shipped        # a very late retry is still safe
    assert (await api.upload('planning', 'bom', 'b.xlsx', bom_file())).status_code == 200
    for _ in range(2):  # loading a file again must not repeat the material in transit
        f = stock_file([['ZIP8', 'ZIP', 'MTR', 900], ['WHL', 'WHL Atlas', 'PCS', 900]])
        assert (await api.upload('warehouse', 'stock-B15', 's.xlsx', f)).status_code == 200
    pp = next(m for m in (await api.ok('viewer', 'GET', '/api/materials'))['rows'] if m['plant'] == 'B15' and m['key'] == 'pp')
    assert (pp['on_hand'], pp['in_transit'], pp['requested']) == (0, 10, 20)
    await api.ok('warehouse', 'POST', '/api/requests/MR-1/receive', json={'qty': 10})
    new = plan_file([['B15', 'INV1', 2, 'GT', '', 3300]])
    assert (await api.upload('planning', 'plan', 'p.xlsx', new)).status_code == 200
    assert (await order(api, ref='o4')).json()['rate'] == 3300         # this month's rate wins, also on carried packs
    assert (await api.upload('planning', 'plan', 'p.xlsx', new)).status_code == 200
    ov = await api.ok('viewer', 'GET', '/api/overview')
    consistent(ov, None)
    assert [(x['sku'], x['carried']) for x in ov['items']] == [('INV1', True), ('INV3', True), ('INV1', False)]

    # carried work finishes as usual
    await api.ok('production', 'POST', f'/api/lots/{lot}/barcode', json={'qty': 10})
    await api.ok('warehouse', 'POST', f'/api/bookings/{bk}/dispatch', json={'qty': 7})
    await api.ok('warehouse', 'POST', f'/api/orders/{waiting}/ship')
    await api.ok('warehouse', 'POST', f'/api/plan/{b["id"]}/dispatch', json={'qty': 8})
    consistent(await api.ok('viewer', 'GET', '/api/overview'), None)
    # sending the new plan locks it
    await api.ok('planning', 'POST', '/api/plan/send')
    await make(api, await line(api, 'INV1', carried=False), 1)
    assert (await api.upload('planning', 'plan', 'p.xlsx', new)).status_code == 400

    # closing twice in a row changes nothing more
    one, two = [await api.ok('admin', 'POST', '/api/cycle/close', json={}) for _ in range(2)]
    assert (one['carried_lines'], one['carried_packs']) == (two['carried_lines'], two['carried_packs']) and two['not_started'] == 0


async def test_cancel_bookings(api):
    await load_month(api)
    x = await line(api, 'INV1')
    await make(api, x, 10, 0)
    first, second = [(await prebook(api, qty=5, distributor=d)).json()['bookings'][0] for d in ('A', 'B')]
    await api.ok('production', 'POST', '/api/lots/B-1/barcode', json={'qty': 5})
    await api.ok('warehouse', 'POST', f'/api/bookings/{first}/dispatch', json={'qty': 2})

    url = f'/api/dms/bookings/{first}/cancel'
    assert (await api.dms('POST', url)).status_code == 422
    assert (await api.dms('POST', url + '?distributor=B')).status_code == 400
    assert (await api.dms('POST', url + '?distributor=A')).status_code == 200
    assert (await api.dms('POST', url + '?distributor=A')).status_code == 400
    rows = {b['no']: b for b in (await api.ok('sales', 'GET', '/api/bookings'))['rows']}
    assert rows[first]['state'] == 'Cancelled' and rows[first]['sent'] == 2
    assert rows[second]['allocated'] == 3                              # freed packs go to the next in line

    assert (await api.call('warehouse', 'POST', f'/api/bookings/{second}/cancel')).status_code == 403
    await api.ok('sales', 'POST', f'/api/bookings/{second}/cancel')
    x = await line(api, 'INV1')
    assert (x['open'], x['held'], x['free_incoming'], x['dispatched']) == (3, 0, 5, 2)
    consistent(await api.ok('viewer', 'GET', '/api/overview'), None)

    # the DMS cannot cancel a booking Sales made
    own = await api.ok('sales', 'POST', '/api/bookings', json={'item_id': int(x['id']), 'source': 'SOH', 'type': 'Booking', 'customer': 'A', 'qty': 1})
    assert (await api.dms('POST', f'/api/dms/bookings/{own["no"]}/cancel?distributor=A')).status_code == 400


async def test_dms_references(api):
    # two open-pool lines, so one pre-booking is split in two
    await load_month(api, [['B15', 'INV1', 10, 'GT', '', 3000], ['B15', 'INV1', 10, 'MT', '', 3000]])
    for ch in ('GT', 'MT'):
        await make(api, await line(api, 'INV1', channel=ch), 10, 5)
    res = await asyncio.gather(*[prebook(api, qty=8, ref='b1') for _ in range(4)])
    assert all(r.status_code == 200 for r in res) and len(res[0].json()['bookings']) == 2
    assert all(r.json() == res[0].json() for r in res)
    assert (await dms_sku(api))['incoming'] == 2
    for change in ({'qty': 7}, {'distributor': 'B'}, {'sku': 'INV2'}):
        assert (await prebook(api, **{'qty': 8, 'ref': 'b1', **change})).status_code == 400

    no = (await order(api, ref='o1')).json()['no']
    for change in ({'qty': 6}, {'distributor': 'B'}, {'sku': 'INV2'}):
        r = await order(api, **{'ref': 'o1', **change})
        assert r.status_code == 400 and no not in r.text
    assert (await order(api, ref='o1')).json()['no'] == no
    assert (await dms_sku(api))['open'] == 5


async def test_order_needs_a_rate(api):
    for rate in (None, 0):
        await load_month(api, [['B15', 'INV1', 15, 'GT', '', rate]], send=False)
        assert (await dms_sku(api))['orderable'] is False
    await api.ok('planning', 'POST', '/api/plan/send')
    x = await line(api, 'INV1')
    await make(api, x, 15)
    r = await order(api)
    assert r.status_code == 400 and 'No valid rate' in r.text
    assert any('without one clear rate' in a['title'] for a in (await api.ok('viewer', 'GET', '/api/dashboard'))['alerts'])
    assert (await api.call('sales', 'POST', f'/api/plan/{x["id"]}/rate', json={'rate': 10})).status_code == 403
    assert (await api.call('planning', 'POST', f'/api/plan/{x["id"]}/rate', json={'rate': 0})).status_code == 400
    await api.ok('planning', 'POST', f'/api/plan/{x["id"]}/rate', json={'rate': 3290})
    assert (await order(api)).json()['amount'] == 5 * 3290


async def test_two_rates_in_one_order(api):
    await load_month(api, [['B15', 'INV1', 5, 'GT', '', 3000], ['B15', 'INV1', 5, 'MT', '', 3100]])
    for ch in ('GT', 'MT'):
        await make(api, await line(api, 'INV1', channel=ch), 5)
    assert (await dms_sku(api))['orderable'] is False
    r = await order(api, qty=8)
    assert r.status_code == 400 and 'more than one rate' in r.text
    x = await line(api, 'INV1', channel='MT')
    await api.ok('planning', 'POST', f'/api/plan/{x["id"]}/rate', json={'rate': 3050})      # sets both lines
    assert (await dms_sku(api))['orderable'] is True
    assert (await order(api, qty=8)).json()['amount'] == 8 * 3050


async def test_existing_database_is_upgraded(api):
    """A database made before these columns existed gets them on start-up, and keeps its rows."""
    await load_month(api)
    async with T.engine.begin() as c:
        for q in ('ALTER TABLE lots DROP COLUMN received', 'ALTER TABLE items DROP COLUMN carried', 'ALTER TABLE bookings DROP COLUMN name',
                  'ALTER TABLE bookings DROP COLUMN ref', 'DROP TABLE months',
                  'ALTER TABLE items DROP COLUMN scrapped', 'ALTER TABLE requests DROP COLUMN container', 'ALTER TABLE bookings ALTER COLUMN item_id SET NOT NULL'):
            await c.execute(text(q))
    await T.create_tables()
    await T.create_tables()
    await make(api, await line(api, 'INV1'), 5)
    await api.ok('admin', 'POST', '/api/cycle/close', json={})
    assert (await line(api, 'INV1'))['open'] == 5
