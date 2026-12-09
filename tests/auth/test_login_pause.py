"""Three wrong attempts on one account, then three minutes (Teslim, 7 Dec)."""

from datetime import UTC, datetime, timedelta

from nevo.auth.repositories import ACCOUNT_PAUSE, NETWORK_FAILURES, account_paused_until

T0 = datetime(2026, 12, 7, 20, 0, tzinfo=UTC)


def at(seconds: int, ok: bool = False) -> tuple[datetime, bool]:
    return T0 + timedelta(seconds=seconds), ok


def test_two_wrong_attempts_do_not_pause():
    assert account_paused_until([at(0), at(10)]) is None


def test_the_third_wrong_attempt_pauses_three_minutes_from_itself():
    assert (
        account_paused_until([at(0), at(10), at(20)]) == T0 + timedelta(seconds=20) + ACCOUNT_PAUSE
    )


def test_after_the_pause_there_are_three_fresh_attempts():
    after = 20 + int(ACCOUNT_PAUSE.total_seconds())
    first_pause_end = T0 + timedelta(seconds=after)
    # Two more wrong ones after the pause: still the first pause, now over.
    assert account_paused_until([at(0), at(10), at(20), at(after + 1), at(after + 2)]) == (
        first_pause_end
    )
    # The third after the pause starts a new one.
    assert (
        account_paused_until([at(0), at(10), at(20), at(after + 1), at(after + 2), at(after + 3)])
        == T0 + timedelta(seconds=after + 3) + ACCOUNT_PAUSE
    )


def test_a_right_attempt_clears_the_run():
    assert account_paused_until([at(0), at(10), at(15, ok=True), at(20), at(30)]) is None


def test_a_school_network_is_not_locked_out_by_one_childs_typos():
    assert NETWORK_FAILURES >= 20


def test_the_reset_receipt_prints_the_links_real_lifetime():
    """ME-K19: the app prints the receipt's number, so it must be the link's."""

    from nevo.api.frontend_unblockers import ResetReceipt
    from nevo.auth.repositories import RESET_LINK_LIFETIME

    receipt = ResetReceipt(status="sent", message="-")
    assert receipt.expires_in_minutes * 60 == RESET_LINK_LIFETIME.total_seconds()
