"""Postgres (Supabase) tables and the transaction helper.

Every change runs in one transaction that first takes a Postgres advisory lock, so changes
happen one at a time across all servers. Two people can never take the same packs or the
same material, and a failed change leaves nothing half done.
"""
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from sqlalchemy import (JSON, Boolean, Column, DateTime, Float, ForeignKey, Integer, MetaData, String, Table, Text,
                        UniqueConstraint, select, text)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import create_async_engine

from . import config

md = MetaData()
J = JSON().with_variant(JSONB(), 'postgresql')
TS = DateTime(timezone=True)

users = Table('users', md,
              Column('id', Integer, primary_key=True),
              Column('name', String(80), nullable=False),
              Column('email', String(160), nullable=False, unique=True),
              Column('role', String(20), nullable=False),
              Column('plant', String(20), nullable=False, server_default='Both'),
              Column('active', Boolean, nullable=False, server_default=text('true')),
              Column('password_hash', String(100), nullable=False),
              Column('last_seen', TS))

login_attempts = Table('login_attempts', md,
                       Column('id', Integer, primary_key=True), Column('email', String(160), nullable=False, index=True),
                       Column('at', TS, nullable=False))

meta = Table('meta', md, Column('key', String(40), primary_key=True), Column('value', J, nullable=False))

counters = Table('counters', md, Column('name', String(40), primary_key=True), Column('n', Integer, nullable=False))

bom_rows = Table('bom_rows', md,
                 Column('id', Integer, primary_key=True),
                 Column('fg', String(200), nullable=False), Column('item', String(200)), Column('rm', String(200), nullable=False),
                 Column('dept', String(200)), Column('component', String(200)), Column('qty', Float, nullable=False))

boms = Table('boms', md,
             Column('fg_key', String(200), primary_key=True), Column('sku', String(200), nullable=False),
             Column('name', String(200)), Column('comps', J, nullable=False),
             Column('sub_assembly', Boolean, nullable=False, server_default=text('false')))

materials = Table('materials', md,
                  Column('id', Integer, primary_key=True),
                  Column('plant', String(20), nullable=False), Column('key', String(200), nullable=False),
                  Column('code', String(200)), Column('name', String(200)), Column('unit', String(40)),
                  Column('on_hand', Float, nullable=False, server_default='0'),
                  Column('in_transit', Float, nullable=False, server_default='0'),
                  UniqueConstraint('plant', 'key'))

items = Table('items', md,
              Column('id', Integer, primary_key=True), Column('priority', Integer, nullable=False),
              Column('plant', String(20), nullable=False), Column('sku', String(200), nullable=False, index=True),
              Column('name', String(200)), Column('channel', String(120)), Column('po', String(120), nullable=False, server_default=''),
              Column('rate', Float),
              *[Column(c, Integer, nullable=False, server_default='0') for c in
                ('plan', 'draft', 'released', 'open', 'reserved', 'dispatched', 'ordered', 'scrapped')],
              # carried: stock or work brought over from last month; it is not part of this month's plan
              Column('carried', Boolean, nullable=False, server_default=text('false')),
              Column('bom', J, nullable=False))

plan_rows = Table('plan_rows', md,
                  Column('id', Integer, primary_key=True), Column('plant', String(20)), Column('sku', String(200)),
                  Column('q', Integer), Column('channel', String(120)), Column('po', String(120)), Column('rate', Float))

lots = Table('lots', md,
             Column('id', Integer, primary_key=True), Column('no', String(20), nullable=False, unique=True),
             Column('item_id', Integer, ForeignKey('items.id', ondelete='CASCADE'), nullable=False, index=True),
             Column('qty', Integer, nullable=False), Column('stage', Integer, nullable=False, server_default='0'),
             Column('eta', String(10), nullable=False), Column('plant', String(20)), Column('started_at', TS),
             # job-work batches: packs back from the job worker and not yet barcoded
             Column('received', Integer, nullable=False, server_default='0'))

requests = Table('requests', md,
                 Column('id', Integer, primary_key=True), Column('no', String(20), nullable=False, unique=True),
                 Column('plant', String(20)), Column('key', String(200)), Column('name', String(200)), Column('unit', String(40)),
                 Column('qty', Float), Column('status', String(20)), Column('raised_at', TS), Column('raised_by', String(80)),
                 Column('shipped_at', TS), Column('received', Float, server_default='0'), Column('received_at', TS),
                 Column('container', String(60)))

bookings = Table('bookings', md,
                 Column('id', Integer, primary_key=True), Column('no', String(20), nullable=False, unique=True),
                 # empty once a closed month's finished booking is history only
                 Column('item_id', Integer, ForeignKey('items.id', ondelete='CASCADE'), index=True),
                 Column('sku', String(200)), Column('name', String(200)), Column('qty', Integer), Column('customer', String(80)),
                 Column('source', String(20)), Column('type', String(20)),
                 Column('allocated', Integer, server_default='0'), Column('sent', Integer, server_default='0'),
                 Column('created_at', TS), Column('expires_at', TS), Column('state', String(20)), Column('distributor', String(120)),
                 Column('ref', String(120), index=True))  # one DMS pre-booking can span several plan lines

orders = Table('orders', md,
               Column('id', Integer, primary_key=True), Column('no', String(20), nullable=False, unique=True),
               Column('ref', String(120), unique=True), Column('sku', String(200)), Column('name', String(200)),
               Column('qty', Integer), Column('rate', Float), Column('amount', Float), Column('distributor', String(120)),
               Column('status', String(20)), Column('placed_at', TS), Column('dispatched_at', TS), Column('lines', J))

# One row per closed month: the figures and every record as they stood at close
months = Table('months', md,
               Column('id', Integer, primary_key=True), Column('label', String(40), nullable=False),
               Column('closed_at', TS, nullable=False), Column('closed_by', String(80)),
               Column('summary', J, nullable=False), Column('data', J, nullable=False))

activity = Table('activity', md,
                 Column('id', Integer, primary_key=True), Column('at', TS, nullable=False, index=True),
                 Column('who', String(80)), Column('team', String(40)), Column('msg', Text))

# Changes to tables that may already exist (create_all only adds missing tables). Safe to repeat.
UPGRADES = [
    'ALTER TABLE items ADD COLUMN IF NOT EXISTS scrapped INTEGER DEFAULT 0 NOT NULL',
    'ALTER TABLE requests ADD COLUMN IF NOT EXISTS container VARCHAR(60)',
    'ALTER TABLE lots ADD COLUMN IF NOT EXISTS received INTEGER DEFAULT 0 NOT NULL',
    'ALTER TABLE items ADD COLUMN IF NOT EXISTS carried BOOLEAN DEFAULT false NOT NULL',
    'ALTER TABLE bookings ALTER COLUMN item_id DROP NOT NULL',
    'ALTER TABLE bookings ADD COLUMN IF NOT EXISTS name VARCHAR(200)',
    'ALTER TABLE bookings ADD COLUMN IF NOT EXISTS ref VARCHAR(120)',
    'CREATE INDEX IF NOT EXISTS ix_bookings_ref ON bookings (ref)',
]

engine = None


def connect(url=None):
    global engine
    url = config.async_url(url or config.DATABASE_URL)
    # statement_cache_size=0 keeps asyncpg working behind Supabase's transaction pooler too
    engine = create_async_engine(url, pool_pre_ping=True, connect_args={'statement_cache_size': 0})
    return engine


async def create_tables():
    async with engine.begin() as c:
        await c.run_sync(md.create_all)
        for sql in UPGRADES:
            await c.execute(text(sql))
        # Supabase publishes the public schema through its REST API. The app talks to Postgres directly,
        # so row level security with no policies keeps every table closed to that API.
        for t in md.sorted_tables:
            await c.execute(text(f'ALTER TABLE {t.name} ENABLE ROW LEVEL SECURITY'))


def now():
    return datetime.now(timezone.utc)


@asynccontextmanager
async def tx():
    """One change: a transaction holding the app-wide write lock."""
    async with engine.begin() as c:
        await c.execute(text('SELECT pg_advisory_xact_lock(424242)'))
        yield c


@asynccontextmanager
async def read():
    async with engine.connect() as c:
        yield c


async def rows(c, stmt):
    return [dict(r._mapping) for r in (await c.execute(stmt))]


async def one(c, stmt):
    r = (await c.execute(stmt)).first()
    return dict(r._mapping) if r else None


async def get_meta(c, key, default=None):
    r = await one(c, select(meta.c.value).where(meta.c.key == key))
    return r['value'] if r else default


async def set_meta(c, key, value):
    from sqlalchemy.dialects.postgresql import insert
    st = insert(meta).values(key=key, value=value)
    await c.execute(st.on_conflict_do_update(index_elements=['key'], set_={'value': st.excluded.value}))


async def next_nos(c, name, prefix, count, start=0):
    """The next `count` numbers of a series, taken in one step."""
    from sqlalchemy.dialects.postgresql import insert
    st = insert(counters).values(name=name, n=count)
    st = st.on_conflict_do_update(index_elements=['name'], set_={'n': counters.c.n + count}).returning(counters.c.n)
    n = (await c.execute(st)).scalar_one()
    return [f'{prefix}{k + start}' for k in range(n - count + 1, n + 1)]


async def next_no(c, name, prefix, start=0):
    return (await next_nos(c, name, prefix, 1, start))[0]


async def log(c, who, team, msg):
    await c.execute(activity.insert().values(at=now(), who=who, team=team, msg=msg))
    v = await get_meta(c, 'sync', {'v': 0})
    await set_meta(c, 'sync', {'v': v.get('v', 0) + 1, 'at': now().isoformat()})
