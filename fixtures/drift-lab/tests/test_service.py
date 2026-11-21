import pytest

from payments.service import PaymentService


def test_pay_returns_a_receipt_for_the_amount():
    receipt = PaymentService().pay(1250)
    assert receipt.amount == 1250


def test_each_payment_gets_its_own_reference():
    service = PaymentService()
    assert service.pay(100).reference != service.pay(100).reference


def test_receipts_are_kept_in_order():
    service = PaymentService()
    service.pay(100)
    service.pay(250)
    assert [r.amount for r in service.receipts] == [100, 250]


def test_total_paid_sums_the_receipts():
    service = PaymentService()
    service.pay(100)
    service.pay(250)
    assert service.total_paid() == 350


def test_pay_rejects_an_amount_that_is_not_positive():
    for amount in (0, -5):
        with pytest.raises(ValueError):
            PaymentService().pay(amount)


def test_pay_rejects_an_amount_that_is_not_whole_cents():
    with pytest.raises(TypeError):
        PaymentService().pay(12.5)
