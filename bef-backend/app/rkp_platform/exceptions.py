from rest_framework.exceptions import APIException, ValidationError
from rest_framework.views import exception_handler

from .observability import validation_codes


def logging_exception_handler(exc, context):
    response = exception_handler(exc, context)
    drf_request = context.get("request")
    request = getattr(drf_request, "_request", None)
    if request is not None:
        try:
            if isinstance(exc, ValidationError):
                request._observability_code = "validation_error"
                request._observability_validation = validation_codes(
                    exc.get_codes(), codes_only=True
                )
            elif isinstance(exc, APIException):
                request._observability_code = str(exc.default_code)
                if exc.status_code >= 500:
                    request._observability_exception = exc
            else:
                request._observability_exception = exc
                request._observability_code = "internal_error"
        except Exception:
            pass
    return response
