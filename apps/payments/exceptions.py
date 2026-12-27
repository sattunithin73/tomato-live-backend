from rest_framework.exceptions import APIException


class InvalidWebhookSignature(APIException):
    status_code = 401
    default_detail = "Missing, invalid or expired payment signature."
    default_code = "invalid_signature"


class WebhookUnavailable(APIException):
    status_code = 503
    default_detail = "Payment webhook is not configured."
    default_code = "payment_webhook_unavailable"


class PaymentConflict(APIException):
    status_code = 409
    default_detail = "Payment conflicts with the current order or event."
    default_code = "payment_conflict"
