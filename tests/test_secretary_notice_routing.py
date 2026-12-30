"""Request #21 (Hind, 30 Dec 2026): a platform notice from «سكرتارية آفاق طويق» bundling three unrelated alerts was
handed whole to خالد (transport)."""
import os
import pathlib

os.environ.setdefault("DATABASE_URL", "postgresql://unused@localhost/unused")

from app import group_watch, secretary_group

ROOT = pathlib.Path(__file__).resolve().parents[1]
NOTICE = (secretary_group.HEADER + 'تنبيه الإدارة\n▫️ توقف جهاز العمل عن المهمة #10207\n'
          '▫️ ⏰ Hapag-Lloyd لم يرد على طلب التمديد #4\nلإرسال تذكير اكتب: نفذ C36BFD\n▫️ عميل ينتظر رد موظف منذ 21 دقيقة')


def test_platform_notice_is_recognised_even_forwarded():
    assert secretary_group.is_notice(NOTICE)
    assert secretary_group.is_notice('\u200f> ' + NOTICE)
    assert secretary_group.is_notice('📦 تنبيهات تأخرت بسبب توقف القروب (3 رسالة)')
    assert not secretary_group.is_notice('نبغى سعر نقل سطحة للرياض')
    assert not secretary_group.is_notice('')


def test_notice_is_never_an_important_group_message():
    assert not group_watch.important(NOTICE, 0)
    assert not group_watch.important(NOTICE, 1)


def test_secretariat_group_by_name():
    assert secretary_group.is_secretariat_name('سكرتارية افاق طويق')
    assert secretary_group.is_secretariat_name('سكرتارية آفاق طويق')
    assert not secretary_group.is_secretariat_name('ميناء جدة مكتب آفاق طويق للتخليص مواقيد')


def test_dispatch_skips_secretariat_group_and_notices():
    src = (ROOT / 'app' / 'group_dispatch.py').read_text(encoding='utf-8')
    assert "group_name ~ 'سكرتارية" in src  # pending() never picks the secretariat group
    i, j = src.index('def dispatch(burst)'), src.index('key = classify(text, docs)', src.index('def dispatch(burst)'))
    assert 'is_secretariat_name' in src[i:j] and 'is_notice' in src[i:j]


def test_line_reminder_explains_the_confirmation_code():
    src = (ROOT / 'app' / 'line_desk.py').read_text(encoding='utf-8')
    assert 'ليس رقم قضية لدى الخط' in src
