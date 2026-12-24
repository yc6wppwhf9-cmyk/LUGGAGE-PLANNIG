"""Things people do every day: replacing a wrong file, requesting everything short, moving part of a
batch, and planning the rest of a PO in a later month."""
import asyncio

from .conftest import bom_file, plan_file, stock_file
from .test_flow import consistent, load_month
from .test_month_and_dms import line, make


async def on_hand(api, plant, key):
    rows = (await api.ok('planning', 'GET', '/api/materials'))['rows']
    return next(m['on_hand'] for m in rows if m['plant'] == plant and m['key'] == key)


async def test_files_stay_open_until_the_plan_is_sent(api):
    await load_month(api, send=False)
    await api.ok('warehouse', 'POST', '/api/materials/receipt', json={'plant': 'B15', 'key': 'whl', 'qty': 10})
    await api.ok('planning', 'POST', '/api/requests', json={'plant': 'B15', 'key': 'pp', 'qty': 5})
    await api.ok('warehouse', 'POST', '/api/requests/MR-1/ship')
    await api.ok('warehouse', 'POST', '/api/requests/MR-1/receive', json={'qty': 5})
    assert not (await api.ok('viewer', 'GET', '/api/overview'))['started']

    # both files can still be replaced, and the material received stays
    assert (await api.upload('planning', 'bom', 'b.xlsx', bom_file())).status_code == 200
    # a stock file now counts what it lists and leaves the rest alone, also parts the new BOM does not use yet
    f = stock_file([['ZIP8', 'ZIP 8 ANT- THFT', 'MTR', 77], ['NEW1', 'New part', 'PCS', 9]])
    assert (await api.upload('warehouse', 'stock-B15', 's.xlsx', f)).status_code == 200
    assert [await on_hand(api, 'B15', k) for k in ('whl', 'pp', 'zip8', 'new1')] == [410, 1005, 77, 9]
    # Cosmus received nothing: its file is still opening stock
    f = stock_file([['PP', 'PP M312', 'KG', 3]])
    assert (await api.upload('warehouse', 'stock-Cosmus', 's.xlsx', f)).status_code == 200
    r = await api.upload('planning', 'plan', 'p.xlsx', plan_file([['Cosmus', 'INV1', 8, 'GT', '', 3000]]))
    assert r.status_code == 200, r.text
    assert await on_hand(api, 'Cosmus', 'whl') == 0

    await api.ok('planning', 'POST', '/api/plan/send')
    for kind, f in (('bom', bom_file()), ('plan', plan_file([['B15', 'INV1', 8, 'GT', '', 3000]]))):
        assert (await api.upload('planning', kind, 'x.xlsx', f)).status_code == 400


async def test_request_everything_short(api):
    await load_month(api, [['B15', 'INV1', 200, 'GT', '', 3000], ['Cosmus', 'INV2', 40, 'GT', '', 4000]])
    short = [m for m in (await api.ok('planning', 'GET', '/api/materials'))['rows'] if m['short'] > 0]
    assert len(short) > 2
    body = {'items': [{'plant': m['plant'], 'key': m['key']} for m in short]}
    assert (await api.call('warehouse', 'POST', '/api/requests/short', json=body)).status_code == 403
    # two people press at once: only one set of requests
    rs = await asyncio.gather(*[api.call('planning', 'POST', '/api/requests/short', json=body) for _ in range(2)])
    assert sorted(r.status_code for r in rs) == [200, 400]
    reqs = (await api.ok('viewer', 'GET', '/api/requests'))['rows']
    assert {(r['plant'], r['key'], r['qty']) for r in reqs} == {(m['plant'], m['key'], m['short']) for m in short}
    assert len({r['no'] for r in reqs}) == len(reqs) == len(short)
    assert not any(m['short'] for m in (await api.ok('planning', 'GET', '/api/materials'))['rows'])
    r = await api.ok('planning', 'POST', '/api/requests', json={'plant': 'B15', 'key': 'pp', 'qty': 1})
    assert r['no'] == f'MR-{len(short) + 1}'


async def test_move_part_of_a_batch(api):
    await load_month(api)
    x = await line(api, 'INV1')
    no = (await api.ok('production', 'POST', f'/api/plan/{x["id"]}/start', json={'qty': 12, 'eta': '2026-12-30'}))['no']
    new = (await api.ok('production', 'POST', f'/api/lots/{no}/move', json={'qty': 5}))['no']

    async def lots():
        return {l['no']: (l['qty'], l['stage'], l['eta']) for l in (await api.ok('viewer', 'GET', '/api/lots'))['rows']}

    assert await lots() == {no: (7, 0, '2026-12-30'), new: (5, 1, '2026-12-30')}
    for bad in (0, 8):
        assert (await api.call('production', 'POST', f'/api/lots/{no}/move', json={'qty': bad})).status_code == 400
    await api.ok('production', 'POST', f'/api/lots/{no}/move', json={'qty': 7})                 # all of it: same batch
    assert (await lots())[no][:2] == (7, 1) and len(await lots()) == 2
    x = await line(api, 'INV1')
    assert (x['in_process'], x['to_start']) == (12, 3)
    consistent(await api.ok('viewer', 'GET', '/api/overview'), None)


async def test_po_balance_across_months(api):
    def plan(q, po='PO-1'):
        return plan_file([['B15', 'INV3', q, 'Reliance', po, 5000], ['B15', 'INV1', 5, 'GT', '', 3000]])

    async def bal():
        rows = (await api.ok('viewer', 'GET', '/api/plan'))['items']
        return next(x for x in rows if x['po'] and not x['carried'])

    async def close():
        await api.ok('admin', 'POST', '/api/cycle/close', json={})

    await load_month(api, [['B15', 'INV3', 40, 'Reliance', 'PO-1', 5000]])
    assert (await bal())['po_balance'] is None                                 # first month: nothing to compare with
    x = await line(api, 'INV3')
    await make(api, x, 20)
    await api.ok('warehouse', 'POST', f'/api/plan/{x["id"]}/dispatch', json={'qty': 15})
    await close()

    # 40 ordered, 15 sent, 5 ready and carried over: 20 left
    r = (await api.upload('planning', 'plan', 'p.xlsx', plan(40, 'po-1 '))).json()
    assert 'above what is left on the PO' in r['message'] and len(r['po_over']) == 1
    b = await bal()
    assert b['po_balance'] == {'total': 40, 'sent': 15, 'carried': 5, 'left': 20, 'over': 20}
    await api.ok('planning', 'POST', f'/api/plan/{b["id"]}/draft', json={'qty': 20})
    assert (await bal())['po_balance']['over'] == 0
    assert (await api.upload('planning', 'plan', 'p.xlsx', plan(20))).json()['po_over'] == []
    await api.ok('planning', 'POST', '/api/plan/send')
    old = await line(api, 'INV3', carried=True)
    await api.ok('warehouse', 'POST', f'/api/plan/{old["id"]}/dispatch', json={'qty': 5})
    assert (await bal())['po_balance']['left'] == 20                            # dispatching carried packs changes nothing
    await close()

    # a raised PO is sent on purpose: the higher figure becomes the PO quantity
    await api.upload('planning', 'plan', 'p.xlsx', plan(50))
    assert (await bal())['po_balance'] == {'total': 40, 'sent': 20, 'carried': 0, 'left': 20, 'over': 30}
    await api.ok('planning', 'POST', '/api/plan/send')
    log = (await api.ok('viewer', 'GET', '/api/activity'))['rows']
    assert any('sent to Production' in a['msg'] and 'PO-1 INV3' in a['msg'] for a in log)
    await close()
    await api.upload('planning', 'plan', 'p.xlsx', plan(50))
    assert (await bal())['po_balance'] == {'total': 70, 'sent': 20, 'carried': 0, 'left': 50, 'over': 0}
