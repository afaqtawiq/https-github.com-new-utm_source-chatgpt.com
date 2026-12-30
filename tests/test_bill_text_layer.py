import pathlib


def test_hapag_bl_text_layer_gives_bill_and_container():
    from app.load_vision import bill_from_text_layer
    data = (pathlib.Path(__file__).parent / 'fixtures' / 'bl_hlcu_rdbi4.pdf').read_bytes()
    out = bill_from_text_layer(data, {'document_kind': 'other'})
    assert out['bill_no'] == 'HLCUSGN2611RDBI4'
    assert out['container_numbers'] == ['UETU6737234']
    assert out['document_kind'] == 'shipping_document'


def test_reader_bill_is_kept():
    from app.load_vision import bill_from_text_layer
    assert bill_from_text_layer(b'not a pdf', {'bill_no': 'X'}) == {'bill_no': 'X'}
