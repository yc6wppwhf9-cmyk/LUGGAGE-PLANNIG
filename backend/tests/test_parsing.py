import pytest

from app.engine import explode
from app.errors import UserError
from app.parsing import parse_upload

from .conftest import bom_file, plan_file, xlsx


def test_bom_multi_sheet_aliases_and_skips():
    rows, summary = parse_upload('bom', 'europa.xlsx', bom_file())
    by = {(r['fg'], r['rm']): r for r in rows}
    assert by[('INV1', 'ZIP8')]['qty'] == pytest.approx(2.47)        # 1.97 + 0.5 across departments
    assert ('INV1', 'INV1') not in by                               # routing row naming itself
    assert '4 sheets' in summary and 'non-material rows skipped' in summary
    assert by[('INV1', 'ZIP8')]['component'] == 'ZIP 8 ANT- THFT'   # spaces tidied


def test_explode_sub_assembly():
    rows, _ = parse_upload('bom', 'b.xlsx', bom_file())
    boms, info, subs = explode(rows)
    inv1 = {c['key']: c['qty'] for c in boms['inv1']}
    assert inv1['pp'] == pytest.approx(2.5)                         # shell broken down to PP
    assert 'shell-inv1' in subs and 'shell-inv1' not in inv1


def test_all_row_errors_reported_together():
    data = xlsx({'p': [['Plant', 'FG INV', 'Planned packs'], ['B16', 'INV1', 10], ['B15', '', 5], ['B15', 'INV3', 'abc']]})
    with pytest.raises(UserError) as e:
        parse_upload('plan', 'p.xlsx', data)
    msg = str(e.value)
    assert msg.startswith('3 rows need fixing') and 'Row 2' in msg and 'Row 3' in msg and 'Row 4' in msg


def test_number_with_rm_missing_is_an_error():
    data = xlsx({'b': [['FG INV', 'ITEM_NAME', 'RM INV', 'DEPARTMENT', 'COMPONENT NAME', 'COMPONENT_QUANTITY'],
                       ['INV1', 'x', None, None, None, 3]]})
    with pytest.raises(UserError, match='RM INV is empty'):
        parse_upload('bom', 'b.xlsx', data)


def test_plan_ignores_lookup_sheet_and_open_po():
    rows, summary = parse_upload('plan', 'p.xlsx', plan_file([['B15', 'INV1', 10, 'GT', 'STOCK', None],
                                                             ['Cosmus', 'INV2', 5, 'Reliance', 'PO-1', 3000]]))
    assert rows[0]['po'] == '' and rows[0]['rate'] is None and rows[1]['po'] == 'PO-1'
    assert 'ignored sheet without these headers: SKU list' in summary


def test_old_xls_refused():
    with pytest.raises(UserError, match='xlsx'):
        parse_upload('bom', 'old.xls', b'x')


def test_missing_columns_message():
    with pytest.raises(UserError, match='Missing columns: Plant, Planned packs'):
        parse_upload('plan', 'p.csv', b'FG INV\nINV1\n')


def test_stock_with_code_in_component_and_a_name_column():
    """ERP export layout: Component = code, Material name = the name."""
    data = xlsx({'s': [['Component', 'Unit', 'Available', 'Material name'],
                       ['INV32866', 'Mtr', 193.5, 'Bopp Tape (MTR) Plain 18MM 45MTR']]})
    rows, _ = parse_upload('stock', 's.xlsx', data)
    assert rows[0]['code'] == 'INV32866' and rows[0]['component'] == 'Bopp Tape (MTR) Plain 18MM 45MTR'


def test_packing_list_without_headers_or_invoice_layout():
    import pytest
    from app.errors import UserError
    from app.parsing import parse_upload
    from .conftest import xlsx
    with pytest.raises(UserError, match='DESCRIPTION and QUANTITY'):
        parse_upload('packing', 'p.xlsx', xlsx({'s': [['Foo', 'Bar'], [1, 2]]}))
