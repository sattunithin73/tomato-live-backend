from rest_framework.exceptions import APIException


class OrderConflict(APIException):
    status_code = 409
    default_detail = "The request conflicts with the current order state."
    default_code = "order_conflict"
