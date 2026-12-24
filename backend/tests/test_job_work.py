"""Cosmus is a job worker: its packs go on sale only once they are back at B15."""
from .test_flow import consistent, load_month
from .test_month_and_dms import dms_sku, line, make, order, prebook


async def test_packs_come_back_before_they_sell(api):
    await load_month(api, [['Cosmus', 'INV1', 10, 'GT', '', 3000], ['B15', 'INV2', 5, 'GT', '', 4000]])
    lot = await make(api, await line(api, 'INV1'), 10, 0)
    own = await make(api, await line(api, 'INV2'), 5, 0)
    bk = (await prebook(api, qty=2)).json()['bookings'][0]

    async def post(role, step, qty, no=lot):
        r = await api.call(role, 'POST', f'/api/lots/{no}/{step}', json={'qty': qty})
        return r.status_code, r.json().get('detail') or r.json().get('message')

    async def state():
        x, d = await line(api, 'INV1'), await dms_sku(api)
        return x['returning'], x['open'], x['held'], d['open'], d['incoming']

    # packed at Cosmus: arriving, not for sale
    assert await state() == (10, 0, 0, 0, 8)
    code, msg = await post('production', 'barcode', 1)
    assert code == 400 and 'Receive these packs back from Cosmus first' in msg
    assert (await order(api)).status_code == 400
    assert any('10 finished packs still at Cosmus' in a['title'] for a in (await api.ok('viewer', 'GET', '/api/dashboard'))['alerts'])

    # part comes back: only that part can be barcoded
    assert (await post('production', 'return', 6))[0] == 403
    assert (await post('warehouse', 'return', 11))[0] == 400
    assert await post('warehouse', 'return', 6) == (200, f'6 packs of {lot} received at B15 from Cosmus · 4 still there')
    assert await state() == (4, 0, 0, 0, 8)                     # received is not yet barcoded
    assert (await post('production', 'barcode', 7))[0] == 400
    assert (await post('production', 'barcode', 5))[0] == 200
    assert await state() == (4, 3, 2, 3, 5)                     # the waiting booking is filled first
    assert (await post('production', 'barcode', 2))[0] == 400   # one received pack left
    kpis = (await api.ok('viewer', 'GET', '/api/finished-goods'))['kpis']
    assert (kpis['packed'], kpis['returning']) == (1 + 5, 4)

    # a new month keeps track of what is still at Cosmus
    await api.ok('admin', 'POST', '/api/cycle/close', json={})
    assert (await line(api, 'INV1'))['returning'] == 4
    assert (await post('warehouse', 'return', 4))[0] == 200
    assert (await post('warehouse', 'return', 1))[0] == 400
    assert (await post('production', 'barcode', 5))[0] == 200
    assert await state() == (0, 8, 2, 8, 0)
    await api.ok('warehouse', 'POST', f'/api/bookings/{bk}/dispatch', json={'qty': 2})
    consistent(await api.ok('viewer', 'GET', '/api/overview'), None)

    # B15's own batches need no receipt
    code, msg = await post('warehouse', 'return', 1, own)
    assert code == 400 and 'nothing to receive back' in msg
    assert (await post('production', 'barcode', 5, own))[0] == 200


async def test_only_packed_batches_come_back(api):
    await load_month(api, [['Cosmus', 'INV1', 5, 'GT', '', 3000]])
    x = await line(api, 'INV1')
    no = (await api.ok('production', 'POST', f'/api/plan/{x["id"]}/start', json={'qty': 5, 'eta': '2026-12-30'}))['no']
    assert (await api.call('warehouse', 'POST', f'/api/lots/{no}/return', json={'qty': 5})).status_code == 400


async def test_corrections_on_a_cosmus_batch(api):
    await load_month(api, [['Cosmus', 'INV1', 10, 'GT', '', 3000]])
    x = await line(api, 'INV1')
    lot = await make(api, x, 10, 0)

    async def look():
        l = next(l for l in (await api.ok('viewer', 'GET', '/api/lots'))['rows'] if l['no'] == lot)
        return l['qty'], l['ready'], l['to_return']

    await api.ok('warehouse', 'POST', f'/api/lots/{lot}/return', json={'qty': 7})
    r = await api.call('production', 'POST', f'/api/lots/{lot}/back')
    assert r.status_code == 400 and 'already back at B15' in r.text
    # two packs never came back: written off from what is still there
    await api.ok('production', 'POST', f'/api/lots/{lot}/cancel', json={'qty': 2, 'scrap': True})
    assert await look() == (8, 7, 1)
    # one more lost, one of the received packs damaged
    await api.ok('production', 'POST', f'/api/lots/{lot}/cancel', json={'qty': 2, 'scrap': True})
    assert await look() == (6, 6, 0)
    await api.ok('production', 'POST', f'/api/lots/{lot}/barcode', json={'qty': 6})
    # packs taken back from a barcode are already at B15
    lot = (await api.ok('production', 'POST', f'/api/plan/{x["id"]}/unbarcode', json={'qty': 2}))['no']
    assert await look() == (2, 2, 0)
    await api.ok('production', 'POST', f'/api/lots/{lot}/barcode', json={'qty': 2})
    consistent(await api.ok('viewer', 'GET', '/api/overview'), None)
