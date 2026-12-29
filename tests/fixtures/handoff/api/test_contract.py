from contract import shipment_state


def test_delay():
    assert shipment_state("weather") == "amber_hold"
    assert shipment_state("cancel") == "cancelled"
