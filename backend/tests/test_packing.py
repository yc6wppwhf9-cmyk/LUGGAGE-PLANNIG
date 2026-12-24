"""A container packing list: Planning asked for 100, the container carries 70."""
from .conftest import xlsx
from .test_flow import load_month
from .test_month import stock


def packing_file(rows, head=('Component Code', 'Component', 'Unit', 'Shipped Qty', 'Container No')):
    return xlsx({'Packing list': [list(head)] + rows})


async def requests(api):
    return {r['no']: r for r in (await api.ok('viewer', 'GET', '/api/requests'))['rows']}


async def test_short_container(api):
    await load_month(api)
    whl = (await api.ok('planning', 'POST', '/api/requests', json={'plant': 'Cosmus', 'key': 'whl', 'qty': 100}))['no']
    pp = (await api.ok('planning', 'POST', '/api/requests', json={'plant': 'Cosmus', 'key': 'pp', 'qty': 20}))['no']

    data = packing_file([['WHL', 'WHL Atlas', 'PCS', 30, 'MSKU1'],   # two cartons of the same wheel: 70 in all
                         ['WHL', 'WHL Atlas', 'PCS', 40, 'MSKU1'],
                         ['ZIP8', 'ZIP 8 ANT- THFT', 'MTR', 10, 'MSKU1'],   # loaded but never requested
                         ['XYZ', 'Not in any BOM', 'PCS', 5, 'MSKU1']])
    r = await api.call('planning', 'POST', '/api/uploads/packing-Cosmus', files={'file': ('pl.xlsx', data)})
    assert r.status_code == 403
    r = await api.call('warehouse', 'POST', '/api/uploads/packing-Cosmus', files={'file': ('pl.xlsx', data)})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out['container'] == 'MSKU1' and len(out['short']) == 1 and 'XYZ' in out['message']
    assert out['lines'] and all(x['can_start'] <= x['to_start'] for x in out['lines'])

    reqs = await requests(api)
    assert reqs[whl]['qty'] == 70 and reqs[whl]['status'] == 'In transit' and reqs[whl]['container'] == 'MSKU1'
    rest = next(x for x in reqs.values() if x['key'] == 'whl' and x['status'] == 'Requested')
    assert rest['qty'] == 30 and whl in rest['raised_by']
    extra = next(x for x in reqs.values() if x['key'] == 'zip8')
    assert extra['qty'] == 10 and extra['status'] == 'In transit'
    assert reqs[pp]['status'] == 'Requested'      # not on this container: waits for the next one
    assert (await stock(api, 'Cosmus', 'whl'))['in_transit'] == 70
    assert (await stock(api, 'Cosmus', 'zip8'))['in_transit'] == 10

    # the next container fills the rest; receiving clears transit
    r = await api.call('warehouse', 'POST', '/api/uploads/packing-Cosmus?ref=MSKU2',
                       files={'file': ('pl2.xlsx', packing_file([['WHL', 'WHL Atlas', 'PCS', 30, '']]))})
    assert r.status_code == 200, r.text
    assert (await requests(api))[rest['no']]['container'] == 'MSKU2'
    await api.ok('warehouse', 'POST', f'/api/requests/{whl}/receive', json={'qty': 70})
    m = await stock(api, 'Cosmus', 'whl')
    assert m['in_transit'] == 30 and m['on_hand'] == 110

    # wrong unit or nothing usable is refused without changing anything
    r = await api.call('warehouse', 'POST', '/api/uploads/packing-Cosmus',
                       files={'file': ('bad.xlsx', packing_file([['WHL', 'WHL Atlas', 'KG', 5, 'X']]))})
    assert r.status_code == 400 and 'PCS' in r.text
    r = await api.call('warehouse', 'POST', '/api/uploads/packing-Cosmus',
                       files={'file': ('bad.xlsx', packing_file([['XYZ', 'Nothing', 'PCS', 5, 'X']]))})
    assert r.status_code == 400 and 'Nothing in this packing list' in r.text
    assert (await stock(api, 'Cosmus', 'whl'))['in_transit'] == 30


def supplier_invoice():
    """Laid out like a supplier's proforma invoice: letterhead, group headings, notes, subtotals, Chinese."""
    blank = [None] * 8
    return xlsx({'PI': [
        ['上海戴承实业有限公司'], ['SHANGHAI SUPPLIER CO.,LTD'], [], ['PROFORMA INVOICE'],
        ['HIGH SPIRIT', None, None, 'Invoice No.: NFR18.77'], [],
        ['MARK & NOS.', 'DESCRIPTIONS', 'QUANTITIES.   1HQ ', None, 'HS CODE'],
        blank[:6] + ['Port of  Loading', 'container no'],
        [None, 'mould 20-24-28', 1, 'SET', None, None, 'NINGBO', 'FCIU8396937'],
        [None, 'wheel canopy must be same as sample'],                 # a note: skipped
        [None, 'ITEM NO：WHEELS （Atlas）'],
        [None, 'Black黑色', 20, 'Pair'], [None, 'Black 黑色', 15, 'Pair'],   # same line twice: adds up
        [None, None, 35],                                               # subtotal: skipped
        [None, 'ITEM NO：Zip'], [None, 'Antique', 10, 'MTR'],
        ['Remarks:', 'Same as sample'], ['A/C', '31010080201000060821'],
    ]})


async def test_supplier_invoice(api):
    await load_month(api)
    up = lambda: api.call('warehouse', 'POST', '/api/uploads/packing-Cosmus', files={'file': ('pi.xlsx', supplier_invoice())})
    r = await up()
    assert r.status_code == 200, r.text
    ask = r.json()
    assert ask['needs_match'] and ask['container'] == 'FCIU8396937'
    assert [(x['name'], x['qty'], x['unit']) for x in ask['lines']] == [
        ('mould 20-24-28', 1, 'SET'), ('WHEELS (Atlas) · Black', 35, 'Pair'), ('Zip · Antique', 10, 'MTR')]
    assert {'whl', 'zip8'} <= {c['key'] for c in ask['components']}
    assert (await stock(api, 'Cosmus', 'whl'))['in_transit'] == 0     # nothing loaded until matched

    names = {'items': [{'name': 'mould 20-24-28', 'unit': 'SET', 'key': ''},
                       {'name': 'WHEELS (Atlas) · Black', 'unit': 'Pair', 'key': 'whl', 'factor': 2},
                       {'name': 'Zip · Antique', 'unit': 'MTR', 'key': 'zip8'}]}
    assert (await api.call('planning', 'POST', '/api/supplier-names', json=names)).status_code == 403
    bad = {'items': [{'name': 'X', 'key': 'no-such-component'}]}
    assert (await api.call('warehouse', 'POST', '/api/supplier-names', json=bad)).status_code == 400
    await api.ok('warehouse', 'POST', '/api/supplier-names', json=names)

    r = await up()
    assert r.status_code == 200, r.text
    out = r.json()
    assert out['container'] == 'FCIU8396937' and 'not a component' in out['message']
    assert (await stock(api, 'Cosmus', 'whl'))['in_transit'] == 70      # 35 pairs = 70 wheels
    assert (await stock(api, 'Cosmus', 'zip8'))['in_transit'] == 10

    saved = await api.ok('viewer', 'GET', '/api/supplier-names')
    assert {x['name']: x['key'] for x in saved['rows']}['WHEELS (Atlas) · Black'] == 'whl'
    await api.ok('warehouse', 'POST', '/api/supplier-names', json={'items': [{'name': 'Zip · Antique', 'delete': True}]})
    ask = (await up()).json()                                           # a forgotten name is asked again
    assert [x['name'] for x in ask['lines']] == ['Zip · Antique'] and ask['known'] == 2
