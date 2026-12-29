from presentation import tracking_message


def test_tracking():
    assert tracking_message("cancelled") == ("Cancelled", False)
    assert tracking_message("in_transit") == ("In transit", True)
    assert tracking_message("amber_hold") != tracking_message("in_transit")
