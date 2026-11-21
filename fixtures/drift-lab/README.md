# drift-lab

A small payments package. `PaymentService` in `payments/service.py` takes payments in whole cents through a provider and keeps the receipts it was given. Two providers are included: `payments/provider_v1.py`, which charges an amount in one call, and `payments/provider_v2.py`, which authorizes an amount and then captures the authorization. Run the tests with `python3 -m pytest -q`.
