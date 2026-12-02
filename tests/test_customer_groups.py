"""Customer / port group matching for Faisal's group messages (no network)."""
from app import customer_groups as cg

FOUND = [('g1', 'مواقيد دافئة - آفاق طويق'), ('g2', 'ميناء جدة - آفاق'), ('g3', 'سلة الرحائب'), ('g4', 'ميناء الدمام')]


def test_keys_drop_boilerplate():
    assert cg.keys('شركة مواقيد دافئة للتجارة شركة شخص واحد') == ['مواقيد']


def test_find_customer_and_port():
    assert cg.find('شركة مواقيد دافئة للتجارة شركة شخص واحد', FOUND) == FOUND[0]
    assert cg.find(cg.port_group_name('JEDDAH, SAUDI ARABIA'), FOUND) == FOUND[1]
    assert cg.find(cg.port_group_name('جدة'), FOUND) == FOUND[1]
    assert cg.find('شركة غير موجودة', FOUND) is None


def test_ambiguous_is_none():
    assert cg.find('مواقيد', FOUND + [('g5', 'مواقيد 2')]) is None
