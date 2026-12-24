from contextlib import asynccontextmanager
from unittest.mock import AsyncMock
import pytest
from app import service as S
from app.errors import UserError

@asynccontextmanager
async def fake_tx():
    yield type('Connection', (), {'execute': AsyncMock()})()

@pytest.mark.asyncio
@pytest.mark.parametrize('rates', [[None], [0], [-1], [float('inf')], [float('nan')], [2, 3]])
async def test_reject_bad_rates(monkeypatch, rates):
    monkeypatch.setattr(S, 'tx', fake_tx)
    monkeypatch.setattr(S, 'settings', AsyncMock(return_value={'sync_on': True, 'hidden_skus': [], 'min_order': 1}))
    lines = [{'id': i + 1, 'open': 5, 'rate': rate, 'name': 'A', 'carried': False} for i, rate in enumerate(rates)]
    monkeypatch.setattr(S, 'rows', AsyncMock(return_value=lines))
    monkeypatch.setattr(S, 'next_no', AsyncMock(return_value='ORD-1'))
    with pytest.raises(UserError, match='rate'): await S.dms_order('A', 5 * len(rates), 'Buyer')

@pytest.mark.asyncio
async def test_reference_retry(monkeypatch):
    old = {'sku': 'A', 'qty': 5, 'distributor': 'Buyer'}
    monkeypatch.setattr(S, 'tx', fake_tx)
    monkeypatch.setattr(S, 'one', AsyncMock(return_value=old))
    monkeypatch.setattr(S, 'order_out', lambda o: o)
    assert await S.dms_order('A', 5, 'Buyer', 'r') == old
    for sku, qty, buyer in [('B', 5, 'Buyer'), ('A', 6, 'Buyer'), ('A', 5, 'Other')]:
        with pytest.raises(UserError, match='reference'): await S.dms_order(sku, qty, buyer, 'r')