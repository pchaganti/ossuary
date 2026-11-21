"""The first payment provider: one call charges an amount and returns a receipt."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Receipt:
    amount: int
    reference: str


class PaymentProviderV1:
    def __init__(self):
        self._count = 0
        self.charged = []

    def charge(self, amount: int) -> Receipt:
        if amount <= 0:
            raise ValueError("amount must be positive")
        self._count += 1
        self.charged.append(amount)
        return Receipt(amount=amount, reference=f"v1-{self._count:04d}")
