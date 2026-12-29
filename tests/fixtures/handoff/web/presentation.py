"""Translate a tracking state to (message, allow_refresh)."""


def tracking_message(state):
    if state == "cancelled":
        return "Cancelled", False
    return "In transit", True
