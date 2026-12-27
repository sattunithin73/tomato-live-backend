import hashlib
import hmac
import re
import time


TIMESTAMP_TOLERANCE_SECONDS = 300
SIGNATURE_PATTERN = re.compile(r"t=([0-9]{1,12}), *v1=([0-9a-fA-F]{64})")


def signature_digest(secret: str, timestamp_text: str, raw_body: bytes) -> str:
    signed_message = timestamp_text.encode("ascii") + b"." + raw_body
    return hmac.new(secret.encode("utf-8"), signed_message, hashlib.sha256).hexdigest()


def make_signature(secret: str, timestamp: int, raw_body: bytes) -> str:
    timestamp_text = str(timestamp)
    return f"t={timestamp_text},v1={signature_digest(secret, timestamp_text, raw_body)}"


def verify_signature(secret: str, header: str | None, raw_body: bytes, *, now: int | None = None) -> bool:
    """Authenticate the exact wire bytes, with five minutes of clock skew."""
    if not secret or not header or len(header) > 128:
        return False
    match = SIGNATURE_PATTERN.fullmatch(header)
    if match is None:
        return False
    timestamp_text, supplied_digest = match.groups()
    timestamp = int(timestamp_text)
    current_time = int(time.time()) if now is None else now
    if abs(current_time - timestamp) > TIMESTAMP_TOLERANCE_SECONDS:
        return False
    expected = signature_digest(secret, timestamp_text, raw_body)
    return hmac.compare_digest(expected, supplied_digest.lower())
