"""Business contract for shipment tracking."""


def shipment_state(event):
    return {"weather": "amber_hold", "cancel": "cancelled"}.get(event, "in_transit")
