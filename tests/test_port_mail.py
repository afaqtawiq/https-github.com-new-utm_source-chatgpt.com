from app import port_mail as pm


def test_port_senders_and_codes():
    assert pm.is_port('DP World Jeddah <dpwjed.customerservice@dpworld.com>', 'Invoice 1001379616')
    assert pm.is_port('noreply@rsgt.com', 'Gate pass')
    assert not pm.is_port('saudiarabia@service.hlag.com', 'Delivery order')
    assert pm.is_code('Your verification code', '123456')
    assert pm.is_code('Login', 'Your one-time password is 4411')
    assert not pm.is_code('Invoice paid', 'Invoice CE-1419718 paid SR 3735.75')
