"""Send a signed mock-provider payment. Run as python -m scripts.mock_payment."""

import argparse
import json
import os
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import UUID, uuid4

from dotenv import load_dotenv

from apps.payments.signatures import make_signature


def parse_amount(value):
    try:
        amount = Decimal(value)
        if not amount.is_finite() or amount <= 0 or amount > Decimal("9999999999.99") or amount != amount.quantize(Decimal("0.01")):
            raise ValueError
        return amount.quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError) as exc:
        raise argparse.ArgumentTypeError("Amount must be positive, with at most two decimal places.") from exc


def build_body(event_id: str, order_id: UUID, amount: Decimal) -> bytes:
    # Emit the amount as a JSON number without converting the Decimal to a
    # binary float. json.dumps safely escapes both string identifiers.
    return (f'{{"id":{json.dumps(event_id)},"type":"payment.succeeded",'
            f'"data":{{"order_id":{json.dumps(str(order_id))},"amount":{amount:.2f}}}}}').encode("utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="Tomato Live API base URL")
    parser.add_argument("--order-id", required=True, type=UUID)
    parser.add_argument("--amount", required=True, type=parse_amount)
    parser.add_argument("--event-id", default=None, help="Reuse an ID to simulate a provider retry")
    args = parser.parse_args()

    load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)
    secret = os.environ.get("PAYMENT_WEBHOOK_SECRET")
    if not secret:
        parser.error("Set PAYMENT_WEBHOOK_SECRET in your environment or local .env file.")
    event_id = args.event_id or f"evt_{uuid4().hex}"
    raw_body = build_body(event_id, args.order_id, args.amount)
    request = Request(args.base_url.rstrip("/") + "/api/payments/webhook", data=raw_body, method="POST",
                      headers={"Content-Type": "application/json", "X-Signature": make_signature(secret, int(time.time()), raw_body)})
    try:
        with urlopen(request, timeout=15) as response:
            print(f"HTTP {response.status}: {response.read().decode('utf-8')}")
        return 0
    except HTTPError as exc:
        print(f"HTTP {exc.code}: {exc.read().decode('utf-8', errors='replace')}")
        return 1
    except URLError as exc:
        print(f"Request failed: {exc.reason}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
