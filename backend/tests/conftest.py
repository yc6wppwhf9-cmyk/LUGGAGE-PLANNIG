"""API tests require TEST_DATABASE_URL pointing to a dedicated PostgreSQL test database.
Each API test drops and recreates all application tables there."""
import io
import os

APP_DATABASE_URL = os.environ.get('DATABASE_URL')
TEST_DATABASE_URL = os.environ.get('TEST_DATABASE_URL')
os.environ['DATABASE_URL'] = TEST_DATABASE_URL or 'postgresql://postgres@localhost:5433/luggage_test'
os.environ['DMS_KEY'] = 'test-dms-key'
os.environ['SECRET_KEY'] = 'test-secret-long-enough-for-hs256-keys'

import httpx  # noqa: E402
import pytest_asyncio  # noqa: E402
from openpyxl import Workbook  # noqa: E402
from sqlalchemy import insert  # noqa: E402

from app import db as T  # noqa: E402
from app.auth import hash_pw  # noqa: E402
from app.main import app  # noqa: E402

ROLES = ['admin', 'planning', 'warehouse', 'production', 'sales', 'viewer']


@pytest_asyncio.fixture
async def api():
    if not TEST_DATABASE_URL:
        raise RuntimeError('Set TEST_DATABASE_URL to a dedicated test database; API tests drop its tables.')
    from sqlalchemy.engine import make_url
    test_url = make_url(TEST_DATABASE_URL)
    test_db = test_url.database or ''
    if test_url.get_backend_name() != 'postgresql' or not (test_db.startswith('test_') or test_db.endswith('_test')):
        raise RuntimeError('TEST_DATABASE_URL must select a dedicated PostgreSQL test database.')
    if APP_DATABASE_URL and make_url(APP_DATABASE_URL).database == test_db:
        raise RuntimeError('TEST_DATABASE_URL must not use the application database name.')
    T.connect(TEST_DATABASE_URL)
    async with T.engine.begin() as c:
        await c.run_sync(T.md.drop_all)
        await c.run_sync(T.md.create_all)
        await c.execute(insert(T.users), [{'name': r.title(), 'email': f'{r}@hs.test', 'role': r, 'plant': 'Both',
                                           'active': True, 'password_hash': hash_pw('password1')} for r in ROLES])
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
        tokens = {}
        for r in ROLES:
            res = await client.post('/api/auth/login', json={'email': f'{r}@hs.test', 'password': 'password1'})
            tokens[r] = res.json()['token']

        class Api:
            c = client

            async def call(self, role, method, url, **kw):
                return await client.request(method, url, headers={'Authorization': f'Bearer {tokens[role]}'}, **kw)

            async def ok(self, role, method, url, **kw):
                res = await self.call(role, method, url, **kw)
                assert res.status_code == 200, (url, res.status_code, res.text)
                return res.json()

            async def upload(self, role, kind, name, data):
                return await self.call(role, 'POST', f'/api/uploads/{kind}', files={'file': (name, data)})

            async def dms(self, method, url, **kw):
                return await client.request(method, url, headers={'X-Luggage-Key': 'test-dms-key'}, **kw)
        yield Api()
    await T.engine.dispose()


def xlsx(sheets):
    """sheets: {name: [rows]} -> bytes"""
    wb = Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


BOM_HEAD = ['SKU', 'ITEM_NAME', 'RM INV', 'DEPARTMENT', 'COMPONENT NAME', 'COMPONENT_QUANTITY']


def bom_file():
    """Three sizes on three sheets, header 'SKU', trailing cost rows, a shell sub-assembly."""
    def size(fg, name, zip_qty):
        return [BOM_HEAD,
                [fg, name, 'SHELL-' + fg, 'Shell', 'Shell ' + name, 1],
                [fg, name, 'ZIP8', 'Chain', 'ZIP 8  ANT- THFT', zip_qty],
                [fg, name, 'ZIP8', 'Stitching', 'ZIP 8  ANT- THFT', 0.5],  # same RM, second department: adds up
                [fg, name, 'WHL', 'Wheel', 'WHL Atlas', 4],
                [fg, name, fg, 'Routing', 'routing step', 1],               # names itself: skipped
                [fg, name, None, None, None, 'BASIC'],                      # cost lines: skipped
                [fg, name, None, None, None, 'BARCODE']]
    shell = [BOM_HEAD, ['SHELL-INV1', 'Shell 20', 'PP', 'Moulding', 'PP M312', 2.5],
             ['SHELL-INV2', 'Shell 24', 'PP', 'Moulding', 'PP M312', 3],
             ['SHELL-INV3', 'Shell 28', 'PP', 'Moulding', 'PP M312', 3.5]]
    return xlsx({'20inch': size('INV1', 'Europa 20"', 1.97), '24inch': size('INV2', 'Europa 24"', 2.47),
                 '28inch': size('INV3', 'Europa 28"', 2.67), 'shells': shell})


def stock_file(rows):
    return xlsx({'stock': [['Component Code', 'Component', 'Unit', 'Available']] + rows})


def plan_file(rows):
    return xlsx({'Plan': [['Plant', 'Fg INV', 'Planned packs', 'Channel', 'PO', 'Rate']] + rows,
                 'SKU list': [['SKU', 'Finished item'], ['INV1', 'Europa 20"']]})
