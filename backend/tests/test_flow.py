"""One month end to end, checking every page agrees after each step."""
from math import isfinite
from .conftest import bom_file, plan_file, stock_file


async def load_month(api, plan_rows=None, b15=None, cosmus=None, send=True):
    r = await api.upload('planning', 'bom', 'europa.xlsx', bom_file())
    assert r.status_code == 200, r.text
    b15 = b15 or [['PP', 'PP M312', 'KG', 1000], ['ZIP8', 'ZIP 8 ANT- THFT', 'MTR', 500], ['WHL', 'WHL Atlas', 'PCS', 400]]
    cosmus = cosmus or [['PP', 'PP M312', 'KG', 100], ['ZIP8', 'ZIP 8 ANT- THFT', 'MTR', 50], ['WHL', 'WHL Atlas', 'PCS', 40]]
    assert (await api.upload('warehouse', 'stock-B15', 'b15.xlsx', stock_file(b15))).status_code == 200
    assert (await api.upload('warehouse', 'stock-Cosmus', 'c.xlsx', stock_file(cosmus))).status_code == 200
    plan_rows = plan_rows or [['B15', 'INV3', 20, 'Reliance', 'TEST-RRL-001', 5000],
                              ['Cosmus', 'INV2', 40, 'GT', '', 4000],
                              ['B15', 'INV1', 15, 'GT', 'STOCK', 3000]]
    r = await api.upload('planning', 'plan', 'plan.xlsx', plan_file(plan_rows))
    assert r.status_code == 200, r.text
    if send:
        await api.ok('planning', 'POST', '/api/plan/send')
    return r.json()


def consistent(ov, fg):
    for x in ov['items']:
        assert x['plan'] == x['produced'] + x['in_process'] + x['to_start']
        if x['po']:
            assert x['produced'] == x['reserved'] + x['dispatched']
        else:
            assert x['produced'] == x['open'] + x['held'] + x['to_ship'] + x['dispatched']
    assert ov['live']['dispatched'] == sum(x['dispatched'] for x in ov['items'])


async def test_permissions(api):
    assert (await api.upload('sales', 'bom', 'b.xlsx', bom_file())).status_code == 403
    assert (await api.call('viewer', 'POST', '/api/plan/send')).status_code == 403
    assert (await api.c.get('/api/overview')).status_code == 401
    assert (await api.c.get('/api/dms/stock')).status_code == 401
    assert (await api.call('admin', 'GET', '/api/users')).status_code == 200
    assert (await api.call('planning', 'GET', '/api/users')).status_code == 403


async def test_full_month(api):
    res = await load_month(api)
    assert res['lines'] == 3
    ov = await api.ok('viewer', 'GET', '/api/overview')
    po_line = next(x for x in ov['items'] if x['po'] == 'TEST-RRL-001')
    # 28": PP 3.5/pack (shell), ZIP 2.67+0.5=3.17, WHL 4 -> 20 packs need 70 kg PP, 63.4 m zip, 80 wheels: all covered at B15
    assert po_line['material']['can_start'] == 20

    # Cosmus is short: 40 packs need 160 wheels, 40 on hand
    mats = (await api.ok('planning', 'GET', '/api/materials'))['rows']
    whl = next(m for m in mats if m['plant'] == 'Cosmus' and m['key'] == 'whl')
    assert whl['status'] == 'Short' and whl['short'] == 120

    # request it: no longer short, cannot be needed twice
    await api.ok('planning', 'POST', '/api/requests', json={'plant': 'Cosmus', 'key': 'whl', 'qty': 120})
    mats = (await api.ok('planning', 'GET', '/api/materials'))['rows']
    whl = next(m for m in mats if m['plant'] == 'Cosmus' and m['key'] == 'whl')
    assert whl['status'] == 'Requested' and whl['requested'] == 120 and whl['short'] == 0
    assert (await api.call('planning', 'POST', '/api/requests/MR-1/ship')).status_code == 403
    await api.ok('warehouse', 'POST', '/api/requests/MR-1/ship')
    await api.ok('warehouse', 'POST', '/api/requests/MR-1/receive', json={'qty': 120})
    mats = (await api.ok('planning', 'GET', '/api/materials'))['rows']
    whl = next(m for m in mats if m['plant'] == 'Cosmus' and m['key'] == 'whl')
    assert whl['on_hand'] == 160 and whl['in_transit'] == 0 and whl['status'] == 'Covered'

    # make and dispatch the PO line
    pid = po_line['id']
    await api.ok('production', 'POST', f'/api/plan/{pid}/start', json={'qty': 20, 'eta': '2026-12-30'})
    for _ in range(3):
        await api.ok('production', 'POST', '/api/lots/B-1/move')
    await api.ok('production', 'POST', '/api/lots/B-1/barcode', json={'qty': 20})
    await api.ok('warehouse', 'POST', f'/api/plan/{pid}/dispatch', json={'qty': 20})
    ov = await api.ok('viewer', 'GET', '/api/overview')
    line = next(x for x in ov['items'] if x['id'] == pid)
    assert line['dispatched'] == 20 and line['to_start'] == 0 and line['material']['short'] == []
    assert ov['live']['dispatched'] == 20 and ov['live']['planned'] == 75
    consistent(ov, None)

    # open pool: produce 15 x INV1, a DMS order takes 10, cancel gives them back, then ship
    gt = next(x for x in ov['items'] if x['sku'] == 'INV1')
    await api.ok('production', 'POST', f'/api/plan/{gt["id"]}/start', json={'qty': 15, 'eta': '2026-12-30'})
    for _ in range(3):
        await api.ok('production', 'POST', '/api/lots/B-2/move')
    await api.ok('production', 'POST', '/api/lots/B-2/barcode', json={'qty': 15})
    stock = (await api.dms('GET', '/api/dms/stock')).json()
    assert next(s for s in stock['skus'] if s['sku'] == 'INV1')['open'] == 15
    from sqlalchemy import update
    from app import db as T
    for bad_rate in (None, 0, -1, float('inf'), float('nan')):
        async with T.engine.begin() as c:
            await c.execute(update(T.items).where(T.items.c.id == int(gt['id'])).values(rate=bad_rate))
        bad = await api.dms('POST', '/api/dms/orders', json={'sku': 'INV1', 'qty': 10, 'distributor': 'Shree Travels'})
        assert bad.status_code == 400
        stock = (await api.dms('GET', '/api/dms/stock')).json()
        assert next(s for s in stock['skus'] if s['sku'] == 'INV1')['open'] == 15
        if bad_rate is not None and not isfinite(bad_rate):
            assert next(s for s in stock['skus'] if s['sku'] == 'INV1')['rate'] is None
    async with T.engine.begin() as c:
        await c.execute(update(T.items).where(T.items.c.id == int(gt['id'])).values(rate=3000))
    r = await api.dms('POST', '/api/dms/orders', json={'sku': 'INV1', 'qty': 10, 'distributor': 'Shree Travels', 'ref': 'dms-1'})
    assert r.status_code == 200, r.text
    no = r.json()['no']
    again = await api.dms('POST', '/api/dms/orders', json={'sku': 'INV1', 'qty': 10, 'distributor': 'Shree Travels', 'ref': 'dms-1'})
    assert again.json()['no'] == no                                  # retry is safe: no second order
    for changes in ({'sku': 'OTHER'}, {'qty': 9}, {'distributor': 'Other'}):
        payload = {'sku': 'INV1', 'qty': 10, 'distributor': 'Shree Travels', 'ref': 'dms-1'}
        payload.update(changes)
        conflict = await api.dms('POST', '/api/dms/orders', json=payload)
        assert conflict.status_code == 400
    r = await api.dms('POST', '/api/dms/orders', json={'sku': 'INV1', 'qty': 10, 'distributor': 'X'})
    assert r.status_code == 400                                       # only 5 left
    assert (await api.dms('POST', f'/api/dms/orders/{no}/cancel')).status_code == 200
    r = await api.dms('POST', '/api/dms/orders', json={'sku': 'INV1', 'qty': 12, 'distributor': 'Shree Travels'})
    await api.ok('warehouse', 'POST', f'/api/orders/{r.json()["no"]}/ship')
    ov = await api.ok('viewer', 'GET', '/api/overview')
    gt = next(x for x in ov['items'] if x['sku'] == 'INV1')
    assert gt['dispatched'] == 12 and gt['open'] == 3
    consistent(ov, None)

    # sales hold from stock, release puts it back
    b = await api.ok('sales', 'POST', '/api/bookings', json={'item_id': gt['id'], 'source': 'SOH', 'type': '48h hold', 'customer': 'Mehta', 'qty': 3})
    gt2 = next(x for x in (await api.ok('viewer', 'GET', '/api/overview'))['items'] if x['sku'] == 'INV1')
    assert gt2['open'] == 0 and gt2['held'] == 3
    await api.ok('sales', 'POST', f'/api/bookings/{b["no"]}/release')
    gt3 = next(x for x in (await api.ok('viewer', 'GET', '/api/overview'))['items'] if x['sku'] == 'INV1')
    assert gt3['open'] == 3 and gt3['held'] == 0

    # inputs are locked once work started
    r = await api.upload('planning', 'plan', 'plan.xlsx', plan_file([['B15', 'INV1', 5, '', '', None]]))
    assert r.status_code == 400 and 'Work has started' in r.text
    dash = await api.ok('viewer', 'GET', '/api/dashboard')
    assert dash['kpis']['dispatched'] == 32


async def test_incoming_booking_and_dispatch(api):
    await load_month(api)
    ov = await api.ok('viewer', 'GET', '/api/overview')
    gt = next(x for x in ov['items'] if x['sku'] == 'INV1')
    await api.ok('production', 'POST', f'/api/plan/{gt["id"]}/start', json={'qty': 10, 'eta': '2026-12-30'})
    r = await api.dms('POST', '/api/dms/bookings', json={'sku': 'INV1', 'qty': 6, 'distributor': 'Shree Travels'})
    assert r.status_code == 200, r.text
    bk = r.json()['bookings'][0]
    for _ in range(3):
        await api.ok('production', 'POST', '/api/lots/B-1/move')
    await api.ok('production', 'POST', '/api/lots/B-1/barcode', json={'qty': 10})
    ov = await api.ok('viewer', 'GET', '/api/overview')
    gt = next(x for x in ov['items'] if x['sku'] == 'INV1')
    assert gt['held'] == 6 and gt['open'] == 4                         # booking filled first
    await api.ok('warehouse', 'POST', f'/api/bookings/{bk}/dispatch', json={'qty': 6})
    ov = await api.ok('viewer', 'GET', '/api/overview')
    gt = next(x for x in ov['items'] if x['sku'] == 'INV1')
    assert gt['dispatched'] == 6 and gt['held'] == 0


async def test_plan_with_unknown_fg(api):
    await api.upload('planning', 'bom', 'b.xlsx', bom_file())
    r = await api.upload('planning', 'plan', 'p.xlsx', plan_file([['B15', 'NOPE', 5, '', '', None], ['B15', 'NOPE2', 5, '', '', None]]))
    assert r.status_code == 400 and '2 FG INVs with no BOM' in r.text


async def test_cannot_start_more_than_material(api):
    await load_month(api)
    ov = await api.ok('viewer', 'GET', '/api/overview')
    cos = next(x for x in ov['items'] if x['plant'] == 'Cosmus')
    assert cos['can_make'] == 10                                       # 40 wheels / 4
    r = await api.call('production', 'POST', f'/api/plan/{cos["id"]}/start', json={'qty': 11, 'eta': '2026-12-30'})
    assert r.status_code == 400


async def test_stock_count_during_month(api):
    await load_month(api)
    r = await api.upload('warehouse', 'stock-Cosmus', 'count.xlsx', stock_file([['WHL', 'WHL Atlas', 'PCS', 200], ['FOAM', 'Foam', 'PCS', 5]]))
    assert r.status_code == 200 and 'skipped: FOAM' in r.json()['message']
    r = await api.upload('warehouse', 'stock-Cosmus', 'count.xlsx', stock_file([['WHL', 'WHL Atlas', 'KG', 200]]))
    assert r.status_code == 400 and 'counted in PCS' in r.text


async def test_templates_and_health(api):
    assert (await api.c.get('/api/health')).status_code == 200
    r = await api.c.get('/api/templates/bom')
    assert r.status_code == 200 and r.content[:2] == b'PK'
