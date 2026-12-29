def can_discount(paid: int, refunded: int) -> bool:
    """Check discount eligibility for an ordinary order, in minor units."""
    return paid > 0
