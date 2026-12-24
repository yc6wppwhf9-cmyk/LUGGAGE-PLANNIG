"""Plant limits and the sign-in limit."""
import asyncio
from datetime import timedelta

from sqlalchemy import update

from app import config, db as T

from .test_flow import load_month
from .test_month_and_dms import line, make, order, prebook


async def set_plant(role, plant):
    async with T.engine.begin() as c:
        await c.execute(update(T.users).where(T.users.c.role == role).values(plant=plant))


async def test_one_plant_people_change_only_their_plant(api):
    from .conftest import stock_file
    await load_month(api, [['B15', 'INV1', 6, 'GT', '', 3000], ['Cosmus', 'INV1', 6, 'GT', '', 3000],
                           ['Cosmus', 'INV2', 4, 'Reliance', 'PO-1', 4000]])
    cos = await line(api, 'INV1', plant='Cosmus')
    po = await line(api, 'INV2')
    for r in ('warehouse', 'production', 'planning', 'sales', 'admin'):
        await set_plant(r, 'B15')

    async def refused(role, url, **body):
        r = await api.call(role, 'POST', url, json=body)
        assert r.status_code == 403 and 'You work at B15' in r.text, (url, r.text)

    f = stock_file([['PP', 'PP M312', 'KG', 1]])
    assert (await api.upload('warehouse', 'stock-Cosmus', 's.xlsx', f)).status_code == 403
    await refused('warehouse', '/api/materials/receipt', plant='Cosmus', key='pp', qty=1)
    await api.ok('warehouse', 'POST', '/api/materials/receipt', json={'plant': 'B15', 'key': 'pp', 'qty': 1})
    await api.ok('planning', 'POST', '/api/requests', json={'plant': 'Cosmus', 'key': 'pp', 'qty': 5})  # planning covers both
    await refused('warehouse', '/api/requests/MR-1/ship')
    await api.ok('admin', 'POST', '/api/requests/MR-1/ship')                                            # so does an admin
    await refused('warehouse', '/api/requests/MR-1/receive', qty=5)

    await refused('production', f'/api/plan/{cos["id"]}/start', qty=1, eta='2026-12-30')
    await set_plant('production', 'Cosmus')
    lot = await make(api, cos, 6, 0)
    lot2 = await make(api, po, 4, 0)
    r = await api.call('production', 'POST', f'/api/lots/{lot}/barcode', json={'qty': 6})
    assert r.status_code == 403 and 'You work at Cosmus' in r.text                # packs are barcoded at B15
    await set_plant('production', 'B15')
    await refused('production', f'/api/lots/{lot}/move')
    from .test_packing import packing_file
    f = packing_file([['PP', 'PP M312', 'KG', 1, 'C1']])
    assert (await api.upload('warehouse', 'packing-Cosmus', 'p.xlsx', f)).status_code == 403
    assert (await api.upload('warehouse', 'packing-B15', 'p.xlsx', f)).status_code == 200
    await make(api, await line(api, 'INV1', plant='B15'), 6)
    bk = (await prebook(api, qty=1)).json()['bookings'][0]
    await api.ok('warehouse', 'POST', f'/api/lots/{lot}/return', json={'qty': 6})
    await api.ok('production', 'POST', f'/api/lots/{lot}/barcode', json={'qty': 6})
    no = (await order(api, qty=8)).json()['no']                                  # packs made at both plants

    # everything finished is at B15, so B15 people dispatch it and Cosmus people do not
    out = [(f'/api/plan/{po["id"]}/dispatch', {'qty': 1}), (f'/api/bookings/{bk}/dispatch', {'qty': 1}), (f'/api/orders/{no}/ship', {})]
    await set_plant('warehouse', 'Cosmus')
    for url, body in out + [(f'/api/lots/{lot2}/return', {'qty': 1})]:
        r = await api.call('warehouse', 'POST', url, json=body)
        assert r.status_code == 403 and 'You work at Cosmus' in r.text, (url, r.text)
    await set_plant('warehouse', 'B15')
    await api.ok('warehouse', 'POST', f'/api/lots/{lot2}/return', json={'qty': 4})
    await api.ok('production', 'POST', f'/api/lots/{lot2}/barcode', json={'qty': 4})
    for url, body in out:
        await api.ok('warehouse', 'POST', url, json=body)


async def test_sign_in_limit(api):
    async def login(email, pw):
        return (await api.c.post('/api/auth/login', json={'email': email, 'password': pw})).status_code

    n = config.LOGIN_TRIES
    for _ in range(n - 1):
        assert await login('sales@hs.test', 'wrong') == 401
    assert await login('Sales@hs.test ', 'password1') == 200                   # signing in starts the count again
    codes = await asyncio.gather(*[login('sales@hs.test', 'wrong') for _ in range(n + 5)])
    assert sorted(codes) == [401] * n + [429] * 5                              # also when sent all at once
    assert await login('sales@hs.test', 'password1') == 429
    assert await login('planning@hs.test', 'password1') == 200                 # other people are not affected
    assert [await login('nobody@hs.test', 'x') for _ in range(n + 1)] == [401] * n + [429]

    # it ends by itself
    async with T.engine.begin() as c:
        await c.execute(update(T.login_attempts).values(at=T.now() - timedelta(minutes=config.LOGIN_WINDOW_MIN + 1)))
    assert await login('sales@hs.test', 'password1') == 200

    # or when an admin sets a new password
    for _ in range(n):
        await login('sales@hs.test', 'wrong')
    uid = next(u['id'] for u in await api.ok('admin', 'GET', '/api/users') if u['role'] == 'sales')
    await api.ok('admin', 'PUT', f'/api/users/{uid}', json={'name': 'Sales', 'email': 'sales@hs.test', 'role': 'sales', 'password': 'password2'})
    assert await login('sales@hs.test', 'password2') == 200


async def test_bad_tokens(api):
    import jwt
    now = T.now()
    for bad in ('x', jwt.encode({'sub': '1'}, 'other-key-other-key-other-key-1234', algorithm='HS256'),
                jwt.encode({'sub': '1'}, None, algorithm='none'),
                jwt.encode({'sub': '1', 'exp': now.timestamp() - 5}, config.SECRET_KEY, algorithm='HS256')):
        assert (await api.c.get('/api/auth/me', headers={'Authorization': f'Bearer {bad}'})).status_code == 401
