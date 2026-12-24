"""High Spirit luggage operations API.

Teams: Planning, Warehouse, Production, Sales and Admin sign in here. The DMS talks to the
/api/dms/* routes with the shared X-Luggage-Key: it reads luggage stock, places distributor
orders, cancels them and pre-books incoming stock.
"""
import io
import logging
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.encoders import jsonable_encoder
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from openpyxl import Workbook
from pydantic import BaseModel, Field
from sqlalchemy import func, insert, select, update

from . import config, db as T, service as S, views as V
from .auth import clear_attempts, current_user, dms_key, hash_pw, need, public, sign_in, token_for
from .errors import Forbidden, NotFound, UserError
from .parsing import FORMATS, parse_upload

log = logging.getLogger('luggage')


@asynccontextmanager
async def lifespan(app):
    T.connect()
    await T.create_tables()
    if config.ADMIN_EMAIL and config.ADMIN_PASSWORD:
        async with T.tx() as c:
            n = (await c.execute(select(func.count()).select_from(T.users))).scalar_one()
            if not n:
                await c.execute(insert(T.users).values(name=config.ADMIN_NAME, email=config.ADMIN_EMAIL.lower(), role='admin',
                                                       plant='Both', active=True, password_hash=hash_pw(config.ADMIN_PASSWORD)))
                log.warning('Created the first admin: %s', config.ADMIN_EMAIL)
    yield
    await T.engine.dispose()


app = FastAPI(title='High Spirit luggage operations', lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=config.CORS_ORIGINS, allow_methods=['*'], allow_headers=['*'])


@app.exception_handler(UserError)
async def _user_error(request: Request, exc: UserError):
    return JSONResponse(status_code=400, content={'detail': str(exc)})


@app.exception_handler(NotFound)
async def _not_found(request: Request, exc: NotFound):
    return JSONResponse(status_code=404, content={'detail': str(exc)})


@app.exception_handler(Forbidden)
async def _forbidden(request: Request, exc: Forbidden):
    return JSONResponse(status_code=403, content={'detail': str(exc)})


def ok(data):
    return JSONResponse(jsonable_encoder(data))


@app.get('/api/health')
async def health():
    async with T.read() as c:
        await c.execute(select(1))
    return {'ok': True}


# ------------------------------------------------------------------ sign in and team

class Login(BaseModel):
    email: str = Field(max_length=160)
    password: str = Field(max_length=128)


@app.post('/api/auth/login')
async def login(body: Login):
    u = await sign_in(body.email, body.password)
    return ok({'token': token_for(u), 'user': public(u)})


@app.get('/api/auth/me')
async def me(user=Depends(current_user)):
    return ok(public(user))


class UserIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    email: str = Field(min_length=3, max_length=160)
    role: str
    plant: str = 'Both'
    password: Optional[str] = Field(default=None, min_length=8, max_length=128)
    active: bool = True


@app.get('/api/users')
async def list_users(user=Depends(need('admin'))):
    async with T.read() as c:
        return ok([public(u) for u in await T.rows(c, select(T.users).order_by(T.users.c.name))])


def _check_user(body):
    if body.role not in config.ROLES:
        raise UserError('Choose a role: ' + ', '.join(config.ROLES) + '.')
    if body.plant not in config.PLANTS + ['Both']:
        raise UserError('Plant must be B15, Cosmus or Both.')
    if '@' not in body.email:
        raise UserError('Enter a valid email.')


@app.post('/api/users')
async def add_user(body: UserIn, user=Depends(need('admin'))):
    _check_user(body)
    if not body.password:
        raise UserError('Set a password of at least 8 characters.')
    async with T.tx() as c:
        if await T.one(c, select(T.users.c.id).where(T.users.c.email == body.email.strip().lower())):
            raise UserError('Someone already uses this email.')
        await c.execute(insert(T.users).values(name=body.name.strip(), email=body.email.strip().lower(), role=body.role,
                                               plant=body.plant, active=body.active, password_hash=hash_pw(body.password)))
        await S.log(c, user, f'{body.name} added as {body.role}')
    return ok({'message': f'{body.name} added'})


@app.put('/api/users/{uid}')
async def edit_user(uid: int, body: UserIn, user=Depends(need('admin'))):
    _check_user(body)
    async with T.tx() as c:
        u = await T.one(c, select(T.users).where(T.users.c.id == uid))
        if not u:
            raise NotFound('Person not found.')
        if u['id'] == user['id'] and (body.role != 'admin' or not body.active):
            raise UserError('You cannot remove your own admin access.')
        other = await T.one(c, select(T.users.c.id).where(T.users.c.email == body.email.strip().lower(), T.users.c.id != uid))
        if other:
            raise UserError('Someone already uses this email.')
        vals = {'name': body.name.strip(), 'email': body.email.strip().lower(), 'role': body.role, 'plant': body.plant,
                'active': body.active}
        if body.password:
            vals['password_hash'] = hash_pw(body.password)
        await c.execute(update(T.users).where(T.users.c.id == uid).values(**vals))
        await S.log(c, user, f'{body.name} updated')
    if body.password:  # a new password lets them in at once
        await clear_attempts(vals['email'])
    return ok({'message': f'{body.name} updated'})


# ------------------------------------------------------------------ uploads

KINDS = {'bom': ('bom', 'upload_plan'), 'plan': ('plan', 'upload_plan'),
         'stock-B15': ('stock', 'upload_stock'), 'stock-Cosmus': ('stock', 'upload_stock'),
         'packing-B15': ('packing', 'move_material'), 'packing-Cosmus': ('packing', 'move_material')}


@app.post('/api/uploads/{kind}')
async def upload(kind: str, file: UploadFile = File(...), ref: str = '', user=Depends(current_user)):
    if kind not in KINDS:
        raise NotFound('Unknown upload.')
    fmt, action = KINDS[kind]
    from .auth import allowed
    if not allowed(user, action):
        raise HTTPException(403, f'Your role ({user["role"]}) cannot load this file.')
    data = await file.read(config.MAX_UPLOAD_MB * 1024 * 1024 + 1)
    if len(data) > config.MAX_UPLOAD_MB * 1024 * 1024:
        raise UserError(f'The file is larger than {config.MAX_UPLOAD_MB} MB.')
    rows, summary = parse_upload(fmt, file.filename, data)
    if kind == 'bom':
        return ok(await S.upload_bom(rows, summary, file.filename, user))
    if kind == 'plan':
        return ok(await S.upload_plan(rows, summary, file.filename, user))
    if fmt == 'packing':
        return ok(await S.upload_packing(kind.split('-')[1], rows, file.filename, ref.strip(), user))
    return ok(await S.upload_stock(kind.split('-')[1], rows, summary, file.filename, user))


@app.get('/api/templates/{kind}')
async def template(kind: str):
    if kind not in FORMATS:
        raise NotFound('Unknown template.')
    f = FORMATS[kind]
    wb = Workbook()
    ws = wb.active
    ws.title = f['title'][:31]
    ws.append(f['headers'] + f['optional'])
    sample = {'bom': ['INV26711', 'Traworld Europa 001 20"', 'INV26681', 'Shell', 'Shell Europa 20"', 1],
              'plan': ['B15', 'INV26711', 120, 'GT', 'STOCK', 3290],
              'stock': ['INV26681', 'Shell Europa 20"', 'PCS', 250],
              'packing': ['INV26681', 'Shell Europa 20"', 'PCS', 70, 'MSKU1234567']}[kind]
    ws.append(sample)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(buf, media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                             headers={'Content-Disposition': f'attachment; filename="{kind}-template.xlsx"'})


# ------------------------------------------------------------------ read models

@app.get('/api/overview')
async def overview(user=Depends(current_user)):
    return ok(await V.overview())


@app.get('/api/plan')
async def plan(user=Depends(current_user)):
    return ok(await V.plan_table())


@app.get('/api/fg-shortage')
async def fg_shortage(transit: bool = False, user=Depends(current_user)):
    return ok(await V.fg_shortage(transit))


@app.get('/api/materials')
async def materials(draft: bool = False, user=Depends(current_user)):
    return ok(await V.materials(draft))


@app.get('/api/requests')
async def requests_(user=Depends(current_user)):
    return ok(await V.requests())


@app.get('/api/lots')
async def lots(user=Depends(current_user)):
    return ok(await V.lots())


@app.get('/api/finished-goods')
async def finished_goods(user=Depends(current_user)):
    return ok(await V.finished_goods())


@app.get('/api/bookings')
async def bookings(user=Depends(current_user)):
    return ok(await V.bookings())


@app.get('/api/orders')
async def orders(user=Depends(current_user)):
    return ok(await V.orders())


@app.get('/api/dashboard')
async def dashboard(user=Depends(current_user)):
    return ok(await V.dashboard())


@app.get('/api/activity')
async def activity(team: Optional[str] = None, user=Depends(current_user)):
    return ok(await V.activity(team))


@app.get('/api/sync')
async def sync(user=Depends(current_user)):
    """Cheap change counter: screens poll it and reload only when someone changed something."""
    return ok(await V.sync_meta())


@app.get('/api/dms-link')
async def dms_link(user=Depends(current_user)):
    return ok(await V.dms_link())


# ------------------------------------------------------------------ changes

class Qty(BaseModel):
    qty: float


class Draft(BaseModel):
    qty: int


class Rate(BaseModel):
    rate: float


class Start(BaseModel):
    qty: int
    eta: str


class MaterialQty(BaseModel):
    plant: str
    key: str
    qty: float


class BookIn(BaseModel):
    item_id: int
    source: str
    type: str
    customer: str
    qty: int


@app.post('/api/plan/{item_id}/draft')
async def set_draft(item_id: int, body: Draft, user=Depends(need('send_plan'))):
    return ok(await S.set_draft(item_id, body.qty, user))


@app.post('/api/plan/{item_id}/rate')
async def set_rate(item_id: int, body: Rate, user=Depends(need('send_plan'))):
    return ok(await S.set_rate(item_id, body.rate, user))


@app.post('/api/plan/send')
async def send_plan(user=Depends(need('send_plan'))):
    return ok(await S.send_plan(user))


class CloseIn(BaseModel):
    label: Optional[str] = Field(default=None, max_length=40)


@app.post('/api/cycle/close')
async def close_month(body: CloseIn, user=Depends(need('admin'))):
    return ok(await S.close_month(body.label, user))


@app.get('/api/months')
async def months(user=Depends(current_user)):
    return ok(await V.months())


@app.get('/api/months/{mid}/export')
async def month_export(mid: int, user=Depends(current_user)):
    m = await V.month(mid)
    if not m:
        raise NotFound('Month not found.')
    d = m['data']
    wb = Workbook()
    wb.remove(wb.active)

    def sheet(title, cols, recs):
        ws = wb.create_sheet(title)
        ws.append([h for h, _ in cols])
        for r in recs:
            ws.append([r.get(k) if not isinstance(r.get(k), (dict, list)) else str(r.get(k)) for _, k in cols])

    sheet('Plan lines', [('#', 'priority'), ('Plant', 'plant'), ('FG INV', 'sku'), ('Name', 'name'), ('Channel', 'channel'),
                         ('PO', 'po'), ('Rate', 'rate'), ('Carried in', 'carried_in'), ('Plan', 'plan'), ('Produced', 'produced'),
                         ('In process', 'in_process'), ('Scrapped', 'scrapped'), ('Open', 'open'), ('Reserved', 'reserved'),
                         ('Held', 'held'), ('To ship', 'to_ship'), ('Dispatched', 'dispatched')], d['lines'])
    sheet('DMS orders', [('Order', 'no'), ('Distributor', 'distributor'), ('FG INV', 'sku'), ('Packs', 'qty'), ('Rate', 'rate'),
                         ('Amount', 'amount'), ('Status', 'status'), ('Placed', 'placed_at'), ('Dispatched', 'dispatched_at')], d['orders'])
    sheet('Holds & bookings', [('No', 'no'), ('FG INV', 'sku'), ('Customer', 'customer'), ('Packs', 'qty'), ('Source', 'source'),
                               ('Type', 'type'), ('Allocated', 'allocated'), ('Sent', 'sent'), ('State', 'state'),
                               ('Created', 'created_at')], d['bookings'])
    sheet('Batches open', [('Batch', 'no'), ('Plant', 'plant'), ('Packs', 'qty'), ('Stage', 'stage'), ('Target', 'eta')], d['lots'])
    sheet('Material requests', [('No', 'no'), ('Plant', 'plant'), ('Component', 'name'), ('Unit', 'unit'), ('Qty', 'qty'),
                                ('Status', 'status'), ('Container', 'container'), ('Received', 'received'), ('Raised by', 'raised_by')], d['requests'])
    sheet('Closing stock', [('Plant', 'plant'), ('Code', 'code'), ('Component', 'name'), ('Unit', 'unit'),
                            ('On hand', 'on_hand'), ('In transit', 'in_transit')], d['materials'])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    name = ''.join(ch for ch in m['label'] if ch.isalnum() or ch in '-_') or 'month'
    return StreamingResponse(buf, media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                             headers={'Content-Disposition': f'attachment; filename="luggage-{name}.xlsx"'})


@app.post('/api/requests')
async def new_request(body: MaterialQty, user=Depends(need('request_material'))):
    return ok(await S.request_material(body.plant, body.key, body.qty, user))


class Component(BaseModel):
    plant: str
    key: str


class ShortIn(BaseModel):
    items: list[Component] = Field(min_length=1, max_length=20000)
    draft: bool = False


@app.post('/api/requests/short')
async def request_short(body: ShortIn, user=Depends(need('request_material'))):
    return ok(await S.request_short([(x.plant, x.key) for x in body.items], body.draft, user))


@app.post('/api/requests/{no}/cancel')
async def cancel_request(no: str, user=Depends(need('request_material'))):
    return ok(await S.cancel_request(no, user))


@app.post('/api/requests/{no}/ship')
async def ship_request(no: str, user=Depends(need('move_material'))):
    return ok(await S.ship_request(no, user))


@app.post('/api/requests/{no}/receive')
async def receive_request(no: str, body: Qty, user=Depends(need('move_material'))):
    return ok(await S.receive_request(no, body.qty, user))


class SupplierName(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    unit: str = Field(default='', max_length=40)
    key: str = Field(default='', max_length=200)   # empty: not a component, skip it on every invoice
    factor: float = 1                               # our units in one supplier unit
    delete: bool = False


class SupplierNames(BaseModel):
    items: list[SupplierName] = Field(min_length=1, max_length=2000)


@app.get('/api/supplier-names')
async def supplier_names(user=Depends(current_user)):
    return ok(await S.supplier_names())


@app.post('/api/supplier-names')
async def save_supplier_names(body: SupplierNames, user=Depends(need('move_material'))):
    return ok(await S.save_supplier_names([i.model_dump() for i in body.items], user))


@app.post('/api/materials/receipt')
async def receipt(body: MaterialQty, user=Depends(need('move_material'))):
    return ok(await S.unplanned_receipt(body.plant, body.key, body.qty, user))


@app.post('/api/plan/{item_id}/start')
async def start(item_id: int, body: Start, user=Depends(need('produce'))):
    return ok(await S.start_lot(item_id, body.qty, body.eta, user))


class MoveIn(BaseModel):
    qty: Optional[int] = None  # empty: the whole batch


@app.post('/api/lots/{no}/move')
async def move(no: str, body: Optional[MoveIn] = None, user=Depends(need('produce'))):
    return ok(await S.move_lot(no, user, body.qty if body else None))


@app.post('/api/lots/{no}/return')
async def return_lot(no: str, body: Qty, user=Depends(need('move_material'))):
    return ok(await S.return_lot(no, body.qty, user))


@app.post('/api/lots/{no}/barcode')
async def barcode(no: str, body: Qty, user=Depends(need('produce'))):
    return ok(await S.barcode_lot(no, body.qty, user))


@app.post('/api/lots/{no}/back')
async def move_back(no: str, user=Depends(need('produce'))):
    return ok(await S.move_lot_back(no, user))


class CancelLot(BaseModel):
    qty: int
    scrap: bool = False


@app.post('/api/lots/{no}/cancel')
async def cancel_lot(no: str, body: CancelLot, user=Depends(need('produce'))):
    return ok(await S.cancel_lot(no, body.qty, body.scrap, user))


@app.post('/api/plan/{item_id}/unbarcode')
async def unbarcode(item_id: int, body: Qty, user=Depends(need('produce'))):
    return ok(await S.unbarcode(item_id, body.qty, user))


@app.post('/api/bookings')
async def new_booking(body: BookIn, user=Depends(need('book'))):
    return ok(await S.book(body.item_id, body.source, body.type, body.customer, body.qty, user))


@app.post('/api/bookings/{no}/confirm')
async def confirm(no: str, user=Depends(need('book'))):
    return ok(await S.confirm_booking(no, user))


@app.post('/api/bookings/{no}/release')
async def release(no: str, user=Depends(need('book'))):
    return ok(await S.release_booking(no, user))


@app.post('/api/bookings/{no}/cancel')
async def cancel_booking(no: str, user=Depends(need('book'))):
    return ok(await S.cancel_booking(no, user))


@app.post('/api/bookings/{no}/dispatch')
async def dispatch_booking(no: str, body: Qty, user=Depends(need('dispatch'))):
    return ok(await S.dispatch_booking(no, body.qty, user))


@app.post('/api/plan/{item_id}/dispatch')
async def dispatch_po(item_id: int, body: Qty, user=Depends(need('dispatch'))):
    return ok(await S.dispatch_po(item_id, body.qty, user))


@app.post('/api/orders/{no}/ship')
async def ship_order(no: str, user=Depends(need('dispatch'))):
    return ok(await S.ship_order(no, user))


@app.put('/api/settings')
async def put_settings(body: dict, user=Depends(need('admin'))):
    return ok(await S.save_settings(body, user))


# ------------------------------------------------------------------ DMS link (X-Luggage-Key)

class DmsOrder(BaseModel):
    sku: str
    qty: int
    distributor: str = Field(min_length=1, max_length=120)
    ref: Optional[str] = Field(default=None, max_length=120)  # the DMS order id: makes retries safe


class DmsBook(BaseModel):
    sku: str
    qty: int
    distributor: str = Field(min_length=1, max_length=80)
    ref: Optional[str] = Field(default=None, max_length=120)  # the DMS booking id: makes retries safe


@app.get('/api/dms/stock')
async def dms_stock(_=Depends(dms_key)):
    return ok(await V.dms_stock())


@app.post('/api/dms/orders')
async def dms_order(body: DmsOrder, _=Depends(dms_key)):
    return ok(await S.dms_order(body.sku, body.qty, body.distributor, body.ref))


@app.post('/api/dms/orders/{no}/cancel')
async def dms_cancel(no: str, distributor: Optional[str] = Query(default=None), _=Depends(dms_key)):
    return ok(await S.dms_cancel(no, distributor))


@app.get('/api/dms/orders')
async def dms_orders(distributor: str, _=Depends(dms_key)):
    data = await V.orders()
    return ok({'rows': [o for o in data['rows'] if o['distributor'] == distributor]})


@app.post('/api/dms/bookings')
async def dms_book(body: DmsBook, _=Depends(dms_key)):
    return ok(await S.dms_book(body.sku, body.qty, body.distributor, body.ref))


@app.post('/api/dms/bookings/{no}/cancel')
async def dms_cancel_booking(no: str, distributor: str, _=Depends(dms_key)):
    return ok(await S.dms_cancel_booking(no, distributor))


@app.get('/api/dms/bookings')
async def dms_bookings(distributor: str, _=Depends(dms_key)):
    data = await V.bookings()
    return ok({'rows': [b for b in data['rows'] if b['distributor'] == distributor]})
