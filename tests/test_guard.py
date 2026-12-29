from agent.guard import find_orders, mask


def test_mask_personal_data_keeps_order_numbers():
    text = mask("8600 1234 5678 9012 AB1234567 31234567890123 код из смс 48213 ON-26/02747")
    assert not any(secret in text for secret in ("8600", "AB1234567", "31234567890123", "48213"))
    assert "ON-26/02747" in text


def test_order_number_in_any_spelling():
    for text in ("ON-26/02747", "он-26/02747", "on 26/2747", "ON26/02747", "заказ ОН 26 / 02747?"):
        assert find_orders(text) == ["ON-26/02747"], text


def test_phone_memory_is_not_an_order():
    for text in ("a55 8/256", "Redmi Note 12/256", "S24 12/256", "note 12/256", "pro 16/512"):
        assert find_orders(text) == [], text
