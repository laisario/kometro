"""Small, privacy-conscious HTTP audit events for Django and DRF."""

import json
import logging
import os
import re
import time
import traceback
import uuid
from datetime import datetime, timezone
from itertools import islice

from django.utils.deprecation import MiddlewareMixin
from django.utils.functional import empty


logger = logging.getLogger("rkp_platform.http")
SAFE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
SAFE_CODE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
MAX_EVENT_BYTES = 4096
SAFE_FIELDS = frozenset(
    "non_field_errors items tag choice descricao tipo_de_servico tipo_sinal "
    "minimo preco_calibracao_no_cliente instrumento cliente "
    "criterios_aceitacao "
    "normativos nome setor frequencia_checagem frequencia_calibracao "
    "pontos_de_calibracao posicao numero_de_serie observacao arquivo anexo "
    "certificado email username password grupo endereco empresa uf cidade "
    "bairro "
    "data_validade maior_erro resultados detail".split()
)


def emergency_log(event="observability_failure"):
    """A fixed fallback that cannot recurse into the logging framework."""
    try:
        os.write(2, ('{"event":"' + event + '"}\n').encode("ascii"))
    except Exception:
        pass


class SafeStreamHandler(logging.StreamHandler):
    def handleError(self, record):
        emergency_log("log_handler_failure")


class SafeApplicationFormatter(logging.Formatter):
    """Keep severity and source, excluding untrusted messages."""

    def format(self, record):
        source = (
            record.name
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]{0,95}", record.name)
            else "application"
        )
        safe = getattr(record, "safe_event", None)
        event = safe if isinstance(safe, dict) else {}
        event_name = event.get("event")
        if not isinstance(event_name, str) or not SAFE_CODE.fullmatch(
            event_name
        ):
            event_name = "application_log"
        data = {
            "level": record.levelname,
            "event": event_name,
            "source": source,
        }
        exc_info = getattr(record, "exc_info", None)
        if isinstance(exc_info, tuple) and len(exc_info) == 3:
            exception = exc_info[1]
            if isinstance(exception, BaseException):
                details = safe_traceback(exception)
                event = {**event, "exception_type": details["exception_type"]}
                if details["traceback"]:
                    event.update(details["traceback"][-1])
        for key in (
            "operation",
            "object_id",
            "exception_type",
            "file",
            "function",
            "line",
        ):
            value = event.get(key)
            if type(value) is int and value > 0:
                data[key] = value
            elif isinstance(value, str) and re.fullmatch(
                r"[A-Za-z_][A-Za-z0-9_.]{0,95}", value
            ):
                data[key] = value
        return json.dumps(data, separators=(",", ":"))


class JsonLogFormatter(logging.Formatter):
    """Emit approved fields, never arbitrary messages."""

    def format(self, record):
        event = getattr(record, "http_event", {})
        if not isinstance(event, dict):
            event = {}
        approved = {
            key: event.get(key)
            for key in (
                "request_id",
                "method",
                "endpoint",
                "operation",
                "status",
                "duration_ms",
                "user_id",
                "client_id",
                "error_code",
                "validation_errors",
                "exception_type",
                "traceback",
            )
            if key in event
        }
        request_id = approved.get("request_id")
        if not isinstance(request_id, str) or not re.fullmatch(
            r"[0-9a-f]{32}", request_id
        ):
            approved["request_id"] = None
        base = {
            "timestamp": datetime.fromtimestamp(
                record.created, timezone.utc
            ).isoformat(),
            "level": record.levelname,
            "event": "http_request",
            **approved,
        }

        def encode():
            return json.dumps(base, separators=(",", ":"), ensure_ascii=False)

        encoded = encode()
        if len(encoded.encode("utf-8")) > MAX_EVENT_BYTES:
            base.pop("traceback", None)
            base["validation_errors"] = []
            base["truncated"] = True
            encoded = encode()
        if len(encoded.encode("utf-8")) > MAX_EVENT_BYTES:
            for key in (
                "endpoint",
                "operation",
                "error_code",
                "exception_type",
            ):
                if isinstance(base.get(key), str):
                    base[key] = base[key][:64]
            encoded = encode()
        if len(encoded.encode("utf-8")) > MAX_EVENT_BYTES:
            base = {
                key: base.get(key)
                for key in (
                    "timestamp",
                    "level",
                    "event",
                    "request_id",
                    "status",
                    "truncated",
                )
            }
            encoded = encode()
        return encoded


def validation_codes(value, *, codes_only=False):
    """Flatten DRF error codes, not messages or rejected values."""
    found = []

    def visit(node, field="", depth=0):
        if depth > 8 or len(found) >= 50:
            return
        if isinstance(node, dict):
            for key, item in islice(node.items(), 50):
                if type(key) is int and 0 <= key < 10000:
                    visit(
                        item, f"{field}[]" if field else "items[]", depth + 1
                    )
                elif isinstance(key, str) and key in SAFE_FIELDS:
                    visit(item, f"{field}.{key}" if field else key, depth + 1)
        elif isinstance(node, (list, tuple)):
            for item in node[:50]:
                nested = isinstance(item, (dict, list, tuple))
                child_field = (
                    f"{field}[]"
                    if field and nested
                    else field or "non_field_errors"
                )
                visit(item, child_field, depth + 1)
        else:
            code = getattr(node, "code", None)
            if (
                codes_only
                and code is None
                and isinstance(node, str)
                and SAFE_CODE.fullmatch(node)
            ):
                # get_codes() yields plain strings.
                code = node
            if isinstance(code, str) and SAFE_CODE.fullmatch(code):
                found.append(
                    {"field": field or "non_field_errors", "code": code}
                )

    visit(value)
    return found


def safe_traceback(exc):
    """Frame locations and class only: no exception text, source, or locals."""
    try:
        frames = traceback.extract_tb(exc.__traceback__)[-15:]
    except Exception:
        frames = []
    return {
        "exception_type": type(exc).__name__,
        "traceback": [
            {
                "file": os.path.basename(frame.filename),
                "function": frame.name,
                "line": frame.lineno,
            }
            for frame in frames
        ],
    }


def task_failure_event(operation, exc, *, object_id=None):
    """Small task diagnostic with no exception message or user data."""
    frames = safe_traceback(exc)
    last = frames["traceback"][-1] if frames["traceback"] else {}
    event = {
        "event": "task_failure",
        "operation": operation
        if SAFE_CODE.fullmatch(operation)
        else "unknown",
        "exception_type": frames["exception_type"],
        "file": last.get("file"),
        "function": last.get("function"),
        "line": last.get("line"),
    }
    if type(object_id) is int and object_id > 0:
        event["object_id"] = object_id
    return event


def record_client_id(request, client_id):
    """Attach an ID already resolved by application code, without a lookup."""
    try:
        if type(client_id) is int and client_id > 0:
            django_request = getattr(request, "_request", request)
            django_request._observability_client_id = client_id
    except Exception:
        emergency_log()


def authenticated_ids(request):
    user = getattr(request, "user", None)
    if getattr(user, "_wrapped", None) is empty:
        return (
            None,
            None,
        )  # Do not trigger a session lookup solely for logging.
    if not getattr(user, "is_authenticated", False):
        return None, None
    user_id = getattr(user, "pk", None)
    if not isinstance(user_id, int):
        user_id = None
    resolved = getattr(request, "_observability_client_id", None)
    if type(resolved) is int and resolved > 0:
        return user_id, resolved
    return user_id, None


def endpoint_and_operation(request):
    match = getattr(request, "resolver_match", None)
    if match is None:
        return "unresolved", "unresolved"
    endpoint = match.view_name or "unresolved"
    # Names come from URL configuration, not from URL values.
    action = getattr(match.func, "actions", {}).get(request.method.lower())
    return endpoint, f"{endpoint}.{action or request.method.lower()}"


class RequestObservabilityMiddleware(MiddlewareMixin):
    def process_request(self, request):
        # Never trust a caller-supplied identifier, even a valid UUID.
        try:
            request.request_id = uuid.uuid4().hex
        except Exception:
            try:
                request.request_id = os.urandom(16).hex()
            except Exception:
                request.request_id = None
            emergency_log()
        try:
            request._observability_started = time.monotonic()
        except Exception:
            request._observability_started = None

    def process_exception(self, request, exception):
        try:
            request._observability_exception = exception
        except Exception:
            emergency_log()

    def process_response(self, request, response):
        request_id = getattr(request, "request_id", None)
        if request_id is None:
            return response
        try:
            response["X-Request-ID"] = request_id
        except Exception:
            emergency_log()
            return response
        try:
            self._log_response(request, response, request_id)
        except Exception:
            emergency_log()
        return response

    def _log_response(self, request, response, request_id):
        status = response.status_code
        if status < 400 and request.method in ("GET", "HEAD", "OPTIONS"):
            return
        endpoint, operation = endpoint_and_operation(request)
        user_id, client_id = authenticated_ids(request)
        exception = getattr(request, "_observability_exception", None)
        code = getattr(request, "_observability_code", None)
        errors = getattr(request, "_observability_validation", None)
        if status == 400 and errors is None and hasattr(response, "data"):
            errors = validation_codes(response.data)
        if code is None and status >= 400:
            code = {
                400: "validation_error" if errors else "bad_request",
                401: "not_authenticated",
                403: "permission_denied",
                404: "not_found",
            }.get(status, "internal_error" if status >= 500 else "http_error")
        event = {
            "request_id": request_id,
            "method": request.method,
            "endpoint": endpoint,
            "operation": operation,
            "status": status,
            "duration_ms": round(
                (time.monotonic() - request._observability_started) * 1000, 2
            )
            if request._observability_started is not None
            else None,
            "user_id": user_id,
            "client_id": client_id,
            "error_code": code,
            "validation_errors": errors or [],
        }
        if exception is not None and status >= 500:
            event.update(safe_traceback(exception))
        level = (
            logging.ERROR
            if status >= 500
            else logging.WARNING
            if status >= 400
            else logging.INFO
        )
        logger.log(level, "http_request", extra={"http_event": event})
