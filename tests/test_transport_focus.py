from app.whatsapp_natural import import_on_behalf_reply, transport_request

ASK = ('Need a quote for one pallet, no SABER on our side, dimensions 296cm L x 126cm W x 48cmH, '
       'closed box truck or open truck - either. POL: Dubai,UAE POD: Al-Kharj Saudi Arabia, please include VAT and all documentation')


def test_transport_request_gets_no_import_price_list():
    assert transport_request(ASK)
    assert import_on_behalf_reply(ASK) is None


def test_without_saber_question_still_answered():
    assert import_on_behalf_reply('Can you clear my goods without SABER certificate?')
    assert import_on_behalf_reply('ابي اخلص بضاعة بدون سابر')
