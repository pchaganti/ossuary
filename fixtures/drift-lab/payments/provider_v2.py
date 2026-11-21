"""The second payment provider: authorize an amount, then capture the authorization."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Auth:
    amount: int
    token: str


@dataclass(frozen=True)
class Receipt:
    amount: int
    reference: str


class PaymentProviderV2:
    def __init__(self):
        self._count = 0
        self._open = {}
        self.captured = []

    def authorize(self, amount: int) -> Auth:
        if amount <= 0:
            raise ValueError("amount must be positive")
        self._count += 1
        auth = Auth(amount=amount, token=f"auth-{self._count:04d}")
        self._open[auth.token] = auth
        return auth

    def capture(self, auth: Auth) -> Receipt:
        if self._open.pop(auth.token, None) is None:
            raise ValueError(f"authorization {auth.token} is not open")
        self.captured.append(auth.amount)
        return Receipt(amount=auth.amount, reference=f"v2-{auth.token[5:]}")
