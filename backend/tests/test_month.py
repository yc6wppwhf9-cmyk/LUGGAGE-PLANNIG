"""Sending the plan, undoing production steps, and closing a month."""
from .conftest import plan_file, stock_file
from .test_flow import consistent, load_month


async def line(api, sku, carried=None):
    ov = await api.ok('viewer', 'GET', '/api/overview')
    return next(x for x in ov['items'] if x['sku'] == sku and (carried is None or x['carried'] == carried))


async def stock(api, plant, key):
    rows = (await api.ok('planning', 'GET', '/api/materials'))['rows']
    return next(m for m in rows if m['plant'] == plant and m['key'] == key)


async def make(api, item_id, qty):
    """Start, move to Packed and barcode; returns nothing, uses the newest batch."""
    r = await api.ok('production', 'POST', f'/api/plan/{item_id}/start', json={'qty': qty, 'eta': '2026-12-30'})
    for _ in range(3):
        await api.ok('production', 'POST', f'/api/lots/{r["no"]}/move')
    await api.ok('production', 'POST', f'/api/lots/{r["no"]}/barcode', json={'qty': qty})


async def test_production_waits_for_the_plan(api):
    await load_month(api, send=False)
    gt = await line(api, 'INV1')
    r = await api.call('production', 'POST', f'/api/plan/{gt["id"]}/start', json={'qty': 5, 'eta': '2026-12-30'})
    assert r.status_code == 400 and 'not sent the plan' in r.text
    # the plan is still a draft, so Planning can load it again
    r = await api.upload('planning', 'plan', 'p.xlsx', plan_file([['B15', 'INV1', 8, 'GT', '', 3000]]))
    assert r.status_code == 200, r.text
    await api.ok('planning', 'POST', '/api/plan/send')
    gt = await line(api, 'INV1')
    await api.ok('production', 'POST', f'/api/plan/{gt["id"]}/start', json={'qty': 5, 'eta': '2026-12-30'})
    r = await api.upload('planning', 'plan', 'p.xlsx', plan_file([['B15', 'INV1', 9, 'GT', '', 3000]]))
    assert r.status_code == 400 and 'Work has started' in r.text


async def test_undo_steps(api):
    await load_month(api)
    gt = await line(api, 'INV1')                                       # 15 planned, 4 wheels a pack
    r = await api.ok('production', 'POST', f'/api/plan/{gt["id"]}/start', json={'qty': 10, 'eta': '2026-12-30'})
    no = r['no']
    assert (await stock(api, 'B15', 'whl'))['on_hand'] == 360

    # step back
    assert (await api.call('production', 'POST', f'/api/lots/{no}/back')).status_code == 400
    await api.ok('production', 'POST', f'/api/lots/{no}/move')
    await api.ok('production', 'POST', f'/api/lots/{no}/back')
    assert (await api.ok('viewer', 'GET', '/api/lots'))['rows'][0]['stage'] == 0

    # cancel returns material, scrap does not; both leave the packs to make again
    await api.ok('production', 'POST', f'/api/lots/{no}/cancel', json={'qty': 4})
    assert (await stock(api, 'B15', 'whl'))['on_hand'] == 376
    await api.ok('production', 'POST', f'/api/lots/{no}/cancel', json={'qty': 2, 'scrap': True})
    assert (await stock(api, 'B15', 'whl'))['on_hand'] == 376
    gt = await line(api, 'INV1')
    assert gt['in_process'] == 4 and gt['to_start'] == 11 and gt['scrapped'] == 2
    assert (await api.call('sales', 'POST', f'/api/lots/{no}/cancel', json={'qty': 1})).status_code == 403

    # undo a barcode: free packs go back to Packed as a new batch
    for _ in range(3):
        await api.ok('production', 'POST', f'/api/lots/{no}/move')
    await api.ok('production', 'POST', f'/api/lots/{no}/barcode', json={'qty': 4})
    r = await api.ok('production', 'POST', f'/api/plan/{gt["id"]}/unbarcode', json={'qty': 3})
    back = r['no']
    gt = await line(api, 'INV1')
    assert gt['produced'] == 1 and gt['open'] == 1 and gt['packed'] == 3
    assert (await api.call('production', 'POST', f'/api/plan/{gt["id"]}/unbarcode', json={'qty': 2})).status_code == 400
    consistent(await api.ok('viewer', 'GET', '/api/overview'), None)

    # packs pre-booked by a distributor cannot be cancelled out from under them
    r = await api.dms('POST', '/api/dms/bookings', json={'sku': 'INV1', 'qty': 3, 'distributor': 'Shree Travels'})
    assert r.status_code == 200, r.text
    r = await api.call('production', 'POST', f'/api/lots/{back}/cancel', json={'qty': 1})
    assert r.status_code == 400 and 'pre-booked' in r.text


async def test_close_month_carries_over(api):
    await load_month(api)
    gt = await line(api, 'INV1')
    po = await line(api, 'INV3')
    cos = await line(api, 'INV2')
    await make(api, gt['id'], 15)
    await make(api, po['id'], 20)
    await api.ok('warehouse', 'POST', f'/api/plan/{po["id"]}/dispatch', json={'qty': 15})        # 5 left reserved
    r = await api.dms('POST', '/api/dms/orders', json={'sku': 'INV1', 'qty': 5, 'distributor': 'A'})
    await api.ok('warehouse', 'POST', f'/api/orders/{r.json()["no"]}/ship')                      # 5 shipped
    r = await api.dms('POST', '/api/dms/orders', json={'sku': 'INV1', 'qty': 6, 'distributor': 'B'})
    processing = r.json()['no']                                                                    # 6 to ship
    await api.ok('sales', 'POST', '/api/bookings', json={'item_id': gt['id'], 'source': 'SOH', 'type': 'Booking',
                                                         'customer': 'Mehta', 'qty': 2})          # 2 held, 2 open
    await api.ok('production', 'POST', f'/api/plan/{cos["id"]}/start', json={'qty': 5, 'eta': '2026-12-30'})
    await api.ok('planning', 'POST', '/api/requests', json={'plant': 'Cosmus', 'key': 'whl', 'qty': 10})
    await api.ok('warehouse', 'POST', '/api/requests/MR-1/ship')

    assert (await api.call('planning', 'POST', '/api/cycle/close', json={})).status_code == 403
    r = await api.ok('admin', 'POST', '/api/cycle/close', json={'label': 'Dec 2026'})
    assert r['carried_packs'] == 15 and r['carried_wip'] == 5 and r['carried_lines'] == 3

    # the month is archived and downloadable
    months = (await api.ok('viewer', 'GET', '/api/months'))['rows']
    assert len(months) == 1 and months[0]['label'] == 'Dec 2026'
    assert months[0]['summary']['dispatched'] == 20 and months[0]['summary']['planned'] == 75
    x = await api.call('viewer', 'GET', f'/api/months/{months[0]["id"]}/export')
    assert x.status_code == 200 and x.content[:2] == b'PK'

    # what was in flight carried over, nothing to start, last month's shipments gone
    ov = await api.ok('viewer', 'GET', '/api/overview')
    assert not ov['started'] and ov['carried_from'] == 'Dec 2026' and len(ov['items']) == 3
    consistent(ov, None)
    gt = await line(api, 'INV1')
    assert gt['carried'] and gt['open'] == 2 and gt['held'] == 2 and gt['to_ship'] == 6 and gt['dispatched'] == 0
    assert gt['to_start'] == 0
    assert (await line(api, 'INV3'))['reserved'] == 5
    assert (await line(api, 'INV2'))['in_process'] == 5
    assert (await stock(api, 'Cosmus', 'whl'))['in_transit'] == 10

    # selling carried stock does not lock the new month
    await api.ok('admin', 'PUT', '/api/settings', json={'min_order': 1})
    r = await api.dms('POST', '/api/dms/orders', json={'sku': 'INV1', 'qty': 2, 'distributor': 'C'})
    assert r.status_code == 200, r.text
    assert not (await api.ok('viewer', 'GET', '/api/overview'))['started']

    # load the new month: carried lines stay, in-transit material stays in transit
    await load_month(api, plan_rows=[['B15', 'INV1', 10, 'GT', '', 3000]], send=False)
    assert (await stock(api, 'Cosmus', 'whl'))['in_transit'] == 10
    ov = await api.ok('viewer', 'GET', '/api/overview')
    assert [x['carried'] for x in ov['items']] == [True, True, True, False]
    carried = await line(api, 'INV1', carried=True)
    r = await api.call('planning', 'POST', f'/api/plan/{carried["id"]}/draft', json={'qty': 50})
    assert r.status_code == 400 and 'carried over' in r.text
    await api.ok('planning', 'POST', '/api/plan/send')

    # carried work and stock finish as normal
    await api.ok('warehouse', 'POST', f'/api/orders/{processing}/ship')
    await api.ok('warehouse', 'POST', f'/api/plan/{(await line(api, "INV3"))["id"]}/dispatch', json={'qty': 5})
    lot = next(l for l in (await api.ok('viewer', 'GET', '/api/lots'))['rows'] if l['sku'] == 'INV2')
    for _ in range(3):
        await api.ok('production', 'POST', f'/api/lots/{lot["no"]}/move')
    await api.ok('warehouse', 'POST', f'/api/lots/{lot["no"]}/return', json={'qty': 5})      # made at Cosmus: back to B15 first
    await api.ok('production', 'POST', f'/api/lots/{lot["no"]}/barcode', json={'qty': 5})
    ov = await api.ok('viewer', 'GET', '/api/overview')
    consistent(ov, None)
    assert (await line(api, 'INV2'))['open'] == 5
    assert (await line(api, 'INV1', carried=False))['to_start'] == 10
