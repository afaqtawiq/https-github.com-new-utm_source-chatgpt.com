import datetime as dt
import os
os.environ.setdefault('DATABASE_URL', 'postgresql://x@localhost/x')
from app import do_chain


def test_four_rounds_a_day_and_one_reminder_per_round():
    assert do_chain.SLOTS == (9, 12, 15, 18) and do_chain.CHECK_SLOTS == (8, 11, 14, 17)
    now = dt.datetime.now(do_chain.RIYADH)
    assert do_chain._sent_within({'at': (now - dt.timedelta(hours=1)).isoformat(timespec='minutes')}, do_chain.REMIND_GAP_HOURS)
    assert not do_chain._sent_within({'at': (now - dt.timedelta(hours=3)).isoformat(timespec='minutes')}, do_chain.REMIND_GAP_HOURS)
    assert not do_chain._sent_within({}, do_chain.REMIND_GAP_HOURS)
