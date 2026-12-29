from billing import can_discount


def test_refund():
    assert can_discount(10_002, 3) is False
    assert can_discount(10_002, 1) is True


def test_refund_large_order():
    assert can_discount(20_000, 100) is True


def test_refund_unpaid():
    assert can_discount(0, 0) is False
