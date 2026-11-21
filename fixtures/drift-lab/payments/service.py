"""PaymentService takes payments in whole cents and keeps the receipts it was given."""
from payments.provider_v1 import PaymentProviderV1


class PaymentService:
    def __init__(self, provider=None):
        self.provider = provider or PaymentProviderV1()
        self.receipts = []

    def pay(self, amount_cents):
        if isinstance(amount_cents, bool) or not isinstance(amount_cents, int):
            raise TypeError("amount_cents must be an int")
        if amount_cents <= 0:
            raise ValueError("amount_cents must be positive")
        charge_amount = amount_cents
        receipt = self.provider.charge(charge_amount)
        self.receipts.append(receipt)
        return receipt

    def total_paid(self):
        return sum(r.amount for r in self.receipts)
