"""HTTP observability contract, using no database or external services."""

import json
import logging
import asyncio
from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from unittest.mock import patch
from types import SimpleNamespace

from django.contrib.auth.models import Group, User
from django.test import AsyncClient, SimpleTestCase, override_settings
from django.test import TestCase
from django.urls import path as url_path
from rest_framework import permissions
from rest_framework.exceptions import (
    NotFound,
    PermissionDenied,
    ValidationError,
)
from rest_framework.response import Response
from rest_framework.test import APIClient
from rest_framework.views import APIView
from rest_framework.exceptions import ErrorDetail
from rest_framework_simplejwt.tokens import AccessToken

from instrumentos.views import (
    InstrumentoDoClienteViewSet,
    InstrumentoViewSet,
    file_storage_error_response,
)
from rkp_platform.observability import record_client_id


class ProbeView(APIView):
    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def get(self, request, kind):
        if kind == "nested":
            raise ValidationError(
                {
                    "items": [
                        {
                            "tag": [
                                ValidationError(
                                    "private-value", code="invalid"
                                )
                            ]
                        }
                    ],
                    "non_field_errors": [
                        ValidationError("private-value", code="invalid")
                    ],
                }
            )
        if kind == "forbidden":
            raise PermissionDenied("private-value")
        if kind == "missing":
            raise NotFound("private-value")
        if kind == "crash":
            raise RuntimeError("private-secret")
        if kind == "plain400":
            return Response({"detail": "privatevalue"}, status=400)
        if kind == "field400":
            return Response(
                {
                    "choice": [
                        ErrorDetail("private-secret", code="invalid_choice")
                    ]
                },
                status=400,
            )
        if kind == "request-id":
            return Response({"request_id": request._request.request_id})
        return Response({"ok": True})

    def post(self, request, kind):
        if kind == "resolved-client":
            record_client_id(request, 61)
        if kind == "untrusted-client":
            record_client_id(request, "61")
        return Response({"ok": True}, status=201)


def plain_crash(request):
    raise RuntimeError("plain-private-secret")


class AuthProbeView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        return Response({"ok": True})


urlpatterns = [
    url_path("probe/<str:kind>/", ProbeView.as_view(), name="probe"),
    url_path("plain-crash/", plain_crash, name="plain-crash"),
    url_path("auth-probe/", AuthProbeView.as_view(), name="auth-probe"),
    url_path(
        "instrumentos-empresa/",
        InstrumentoViewSet.as_view({"post": "create"}),
        name="instrumento-empresa-list",
    ),
    url_path(
        "instrumentos/",
        InstrumentoDoClienteViewSet.as_view({"post": "create"}),
        name="instrumento-list",
    ),
    url_path(
        "instrumentos/<int:pk>/",
        InstrumentoDoClienteViewSet.as_view({"patch": "partial_update"}),
        name="instrumento-detail",
    ),
]


@override_settings(ROOT_URLCONF=__name__, DEBUG=False)
class ObservabilityTest(SimpleTestCase):
    def setUp(self):
        from rkp_platform.observability import JsonLogFormatter
        from rkp_platform.observability import SafeStreamHandler

        self.output = StringIO()
        self.handler = SafeStreamHandler(self.output)
        self.handler.setFormatter(JsonLogFormatter())
        self.logger = logging.getLogger("rkp_platform.http")
        self.logger.addHandler(self.handler)
        self.logger.setLevel(logging.INFO)

    def tearDown(self):
        self.logger.removeHandler(self.handler)

    def records(self):
        return [
            json.loads(line) for line in self.output.getvalue().splitlines()
        ]

    def request(
        self, path, method="get", user=None, data=None, token=None, **headers
    ):
        client = APIClient(raise_request_exception=False)
        if user is not None:
            client.force_authenticate(user=user, token=token)
        return getattr(client, method)(
            path, data=data, format="json", **headers
        )

    def test_request_id_is_unique_correlated_and_exposed(self):
        first = self.request(
            "/probe/ok/",
            HTTP_X_REQUEST_ID="attacker-value",
            HTTP_ORIGIN="http://localhost:5173",
        )
        second = self.request("/probe/ok/")
        supplied = "123e4567e89b42d3a456426614174000"
        third = self.request("/probe/ok/", HTTP_X_REQUEST_ID=supplied)
        self.assertEqual(first.status_code, 200)
        self.assertNotEqual(first["X-Request-ID"], second["X-Request-ID"])
        self.assertNotEqual(first["X-Request-ID"], "attacker-value")
        self.assertNotEqual(third["X-Request-ID"], supplied)
        self.assertIn("X-Request-ID", first["Access-Control-Expose-Headers"])

    def test_nested_validation_has_codes_without_values_or_duplicate(self):
        response = self.request("/probe/nested/")
        self.assertEqual(response.status_code, 400)
        logs = self.records()
        self.assertEqual(len(logs), 1)
        event = logs[0]
        self.assertEqual(event["request_id"], response["X-Request-ID"])
        self.assertEqual(event["endpoint"], "probe")
        self.assertEqual(event["status"], 400)
        self.assertEqual(event["error_code"], "validation_error")
        self.assertIn(
            {"field": "items[].tag", "code": "invalid"},
            event["validation_errors"],
        )
        self.assertIn(
            {"field": "non_field_errors", "code": "invalid"},
            event["validation_errors"],
        )
        self.assertNotIn("private-value", self.output.getvalue())
        self.assertGreaterEqual(event["duration_ms"], 0)
        self.assertIn("+", event["timestamp"])

    def test_instrument_endpoints_log_required_fields_and_preserve_response(
        self,
    ):
        staff = User(id=42, username="private-name", is_staff=True)
        for path in ("/instrumentos-empresa/", "/instrumentos/"):
            response = self.request(path, "post", staff, {})
            self.assertEqual(response.status_code, 400)
            self.assertIn("X-Request-ID", response)
            self.assertIn(
                "descricao"
                if path == "/instrumentos-empresa/"
                else "instrumento",
                response.data,
            )
        logs = self.records()
        self.assertEqual(len(logs), 2)
        self.assertEqual(
            [row["endpoint"] for row in logs],
            ["instrumento-empresa-list", "instrumento-list"],
        )
        self.assertTrue(
            any(
                item["code"] == "required"
                for item in logs[0]["validation_errors"]
            )
        )
        self.assertEqual(logs[0]["user_id"], 42)
        self.assertNotIn("private-name", self.output.getvalue())

    def test_real_base_serializer_reports_decimal_codes_without_values(self):
        staff = User(id=42, is_staff=True)
        response = self.request(
            "/instrumentos-empresa/",
            "post",
            staff,
            {
                "descricao": "private-instrument-name",
                "tipo_de_servico": "A",
                "tipo_sinal": "D",
                "minimo": "1.234",
                "preco_calibracao_no_cliente": "1234567890123.45",
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("minimo", response.data)
        self.assertIn("preco_calibracao_no_cliente", response.data)
        errors = self.records()[0]["validation_errors"]
        self.assertIn(
            {"field": "minimo", "code": "max_decimal_places"}, errors
        )
        self.assertIn(
            {"field": "preco_calibracao_no_cliente", "code": "max_digits"},
            errors,
        )
        self.assertNotIn("private-instrument-name", self.output.getvalue())
        self.assertNotIn("1234567890123.45", self.output.getvalue())

    def test_auth_permission_not_found_and_unexpected_error(self):
        cases = [
            ("/auth-probe/", 401, "not_authenticated"),
            ("/probe/forbidden/", 403, "permission_denied"),
            ("/probe/missing/", 404, "not_found"),
            ("/probe/crash/", 500, "internal_error"),
        ]
        for path, status, code in cases:
            response = self.request(path)
            self.assertEqual(response.status_code, status)
            event = self.records()[-1]
            self.assertEqual(event["status"], status)
            self.assertEqual(event["error_code"], code)
            self.assertEqual(event["request_id"], response["X-Request-ID"])
        self.assertEqual(len(self.records()), 4)
        self.assertIn("traceback", self.records()[-1])
        self.assertNotIn("privatevalue", self.output.getvalue())
        self.assertNotIn("private-secret", self.output.getvalue())
        self.assertNotIn("private-value", self.output.getvalue())

    def test_anonymous_user_has_no_client_and_sensitive_url_is_hidden(self):
        response = self.request(
            "/probe/ok/?token=private-secret",
            HTTP_AUTHORIZATION="Bearer private-secret",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.records(), [])  # successful reads are quiet
        response = self.request("/probe/missing/?token=private-secret")
        event = self.records()[0]
        self.assertIsNone(event["user_id"])
        self.assertIsNone(event["client_id"])
        self.assertNotIn("private-secret", self.output.getvalue())

    def test_signed_client_claim_is_logged_only_for_nonstaff_user(self):
        token = AccessToken()
        token["cliente"] = 61
        user = User(id=99, username="private-name", is_staff=False)
        self.request("/probe/missing/", user=user, token=token)
        self.assertIsNone(self.records()[-1]["client_id"])
        self.assertEqual(self.records()[-1]["user_id"], 99)
        self.request(
            "/probe/missing/", user=User(id=42, is_staff=True), token=token
        )
        self.assertIsNone(self.records()[-1]["client_id"])
        self.request("/probe/missing/", user=user, token={"cliente": 61})
        self.assertIsNone(self.records()[-1]["client_id"])
        self.assertNotIn("private-name", self.output.getvalue())

    def test_client_resolved_by_view_is_trusted_for_staff(self):
        staff = User(id=42, is_staff=True)
        self.request("/probe/resolved-client/", method="post", user=staff)
        self.request("/probe/untrusted-client/", method="post", user=staff)
        self.assertEqual(self.records()[0]["client_id"], 61)
        self.assertIsNone(self.records()[1]["client_id"])

    def test_direct_400_responses_do_not_log_error_messages(self):
        self.request("/probe/plain400/")
        self.request("/probe/field400/")
        plain, field = self.records()
        self.assertEqual(plain["error_code"], "bad_request")
        self.assertEqual(plain["validation_errors"], [])
        self.assertEqual(field["error_code"], "validation_error")
        self.assertEqual(
            field["validation_errors"],
            [{"field": "choice", "code": "invalid_choice"}],
        )
        self.assertNotIn("privatevalue", self.output.getvalue())
        self.assertNotIn("private-secret", self.output.getvalue())

    def test_request_id_is_available_inside_the_view(self):
        response = self.request("/probe/request-id/")
        self.assertEqual(response.data["request_id"], response["X-Request-ID"])

    def test_invalid_jwt_and_unresolved_route_have_single_safe_event(self):
        denied = self.request(
            "/auth-probe/", HTTP_AUTHORIZATION="Bearer private-secret"
        )
        missing = self.request("/private-secret/")
        self.assertEqual(denied.status_code, 401)
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(len(self.records()), 2)
        self.assertEqual(self.records()[1]["endpoint"], "unresolved")
        self.assertNotIn("private-secret", self.output.getvalue())

    def test_plain_django_exception_and_successful_write(self):
        crashed = self.request("/plain-crash/")
        created = self.request(
            "/probe/ok/", method="post", data={"secret": "private-secret"}
        )
        self.assertEqual(crashed.status_code, 500)
        self.assertEqual(created.status_code, 201)
        error, success = self.records()
        self.assertEqual(error["request_id"], crashed["X-Request-ID"])
        self.assertEqual(error["exception_type"], "RuntimeError")
        self.assertEqual(error["traceback"][-1]["function"], "plain_crash")
        self.assertEqual(success["level"], "INFO")
        self.assertEqual(success["operation"], "probe.post")
        self.assertNotIn("private-secret", self.output.getvalue())

    def test_caught_storage_error_log_does_not_include_exception_text(self):
        with self.assertLogs("instrumentos.views", level="ERROR") as captured:
            response = file_storage_error_response(
                RuntimeError("private-secret"),
                operation="test",
                calibracao_id=3,
                certificado_id="private-value",
                request_id="safe-id",
            )
        self.assertEqual(response.status_code, 503)
        self.assertIn("request_id=safe-id", captured.output[0])
        self.assertIn("RuntimeError", captured.output[0])
        self.assertNotIn("private-secret", captured.output[0])
        self.assertNotIn("private-value", captured.output[0])

    def test_parallel_requests_keep_separate_context(self):
        with ThreadPoolExecutor(max_workers=8) as executor:
            responses = list(
                executor.map(
                    lambda _: self.request("/probe/missing/"), range(8)
                )
            )
        ids = {response["X-Request-ID"] for response in responses}
        self.assertEqual(len(ids), 8)
        self.assertEqual(
            ids, {event["request_id"] for event in self.records()}
        )

    async def test_async_requests_keep_separate_context(self):
        client = AsyncClient()
        responses = await asyncio.gather(
            *(client.get("/probe/missing/") for _ in range(4))
        )
        ids = {response["X-Request-ID"] for response in responses}
        self.assertEqual(len(ids), 4)
        self.assertEqual(
            ids, {event["request_id"] for event in self.records()}
        )

    def test_failures_in_observation_preserve_business_response(self):
        operations = (
            "rkp_platform.observability.uuid.uuid4",
            "rkp_platform.observability.logger.log",
            "rkp_platform.observability.endpoint_and_operation",
            "rkp_platform.observability.authenticated_ids",
            "rkp_platform.observability.JsonLogFormatter.format",
        )
        for operation in operations:
            with self.subTest(operation=operation):
                with patch(
                    operation, side_effect=RuntimeError("private-secret")
                ):
                    response = self.request("/probe/ok/", method="post")
                self.assertEqual(response.status_code, 201)
                self.assertEqual(response.data, {"ok": True})
                self.assertIn("X-Request-ID", response)

    def test_formatter_failure_emits_fixed_fallback(self):
        with patch(
            "rkp_platform.observability.JsonLogFormatter.format",
            side_effect=RuntimeError("private-secret"),
        ), patch("rkp_platform.observability.emergency_log") as fallback:
            response = self.request("/probe/ok/", method="post")
        self.assertEqual(response.status_code, 201)
        fallback.assert_called()

    def test_instrument_permission_denial_has_no_second_application_log(self):
        view = InstrumentoViewSet()
        client = SimpleNamespace(id=4)
        user = SimpleNamespace(
            is_staff=False,
            clientes=SimpleNamespace(first=lambda: client),
        )
        view.request = SimpleNamespace(user=user, request_id="safe-id")
        with patch(
            "rest_framework.generics.GenericAPIView.get_object",
            return_value=SimpleNamespace(id=8),
        ), patch(
            "instrumentos.views.InstrumentoBaseCliente.objects.filter"
        ) as query, patch("instrumentos.views.logger.error") as extra_log:
            query.return_value.exists.return_value = False
            with self.assertRaises(PermissionDenied):
                view.get_object()
        extra_log.assert_not_called()

    def test_preflight_has_request_id_and_cors_headers(self):
        response = self.request(
            "/probe/ok/",
            method="options",
            HTTP_ORIGIN="http://localhost:5173",
            HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST",
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("X-Request-ID", response)
        self.assertEqual(
            response["Access-Control-Allow-Origin"], "http://localhost:5173"
        )

    def test_real_normativos_list_error_has_indexed_code(self):
        staff = User(id=42, is_staff=True)
        response = self.request(
            "/instrumentos/",
            method="post",
            user=staff,
            data={"normativos": [{"nome": []}]},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn(
            {"field": "normativos[].nome", "code": "invalid"},
            self.records()[-1]["validation_errors"],
        )

    def test_dynamic_keys_and_large_errors_are_bounded(self):
        from rest_framework.exceptions import ErrorDetail
        from rkp_platform.observability import (
            validation_codes,
            JsonLogFormatter,
        )
        from rkp_platform.observability import MAX_EVENT_BYTES

        private_key = "private_person_name"
        errors = {private_key: [ErrorDetail("secret", code="invalid")]}
        self.assertNotIn(private_key, str(validation_codes(errors)))
        record = logging.LogRecord(
            "rkp_platform.http", logging.WARNING, "", 1, "event", (), None
        )
        record.http_event = {
            "request_id": "a" * 32,
            "status": 400,
            "validation_errors": [{"field": "safe_field", "code": "invalid"}]
            * 5000,
        }
        encoded = JsonLogFormatter().format(record)
        self.assertLessEqual(len(encoded.encode("utf-8")), MAX_EVENT_BYTES)
        self.assertEqual(json.loads(encoded)["request_id"], "a" * 32)

    def test_security_formatter_excludes_untrusted_message_and_exception(self):
        from rkp_platform.observability import SafeApplicationFormatter

        record = logging.LogRecord(
            "django.security.DisallowedHost",
            logging.WARNING,
            "",
            1,
            "host=private-secret token=private-secret",
            (),
            RuntimeError("private-secret"),
        )
        encoded = SafeApplicationFormatter().format(record)
        self.assertEqual(
            json.loads(encoded)["source"], "django.security.DisallowedHost"
        )
        self.assertNotIn("private-secret", encoded)

    def test_startup_failure_keeps_safe_exception_category_and_location(self):
        from rkp_platform.observability import SafeApplicationFormatter

        try:
            raise ConnectionError("mysql://user:private-secret@db")
        except ConnectionError:
            import sys

            exc_info = sys.exc_info()
        record = logging.LogRecord(
            "django.db.backends", logging.ERROR, "", 1,
            "mysql://user:private-secret@db", (), exc_info,
        )
        encoded = SafeApplicationFormatter().format(record)
        self.assertEqual(
            json.loads(encoded)["exception_type"], "ConnectionError"
        )
        self.assertIn("file", json.loads(encoded))
        self.assertNotIn("private-secret", encoded)

    def test_celery_loggers_use_safe_handler(self):
        from django.conf import settings

        for name in ("celery", "celery.task", "celery.worker", "celery.beat"):
            self.assertEqual(
                settings.LOGGING["loggers"][name]["handlers"], ["console"]
            )

    def test_task_failure_metadata_is_safe_and_diagnostic(self):
        from rkp_platform.observability import task_failure_event

        try:
            raise RuntimeError("private-secret")
        except RuntimeError as exc:
            event = task_failure_event("document_email", exc, object_id=21)
        self.assertEqual(event["operation"], "document_email")
        self.assertEqual(event["object_id"], 21)
        self.assertEqual(event["exception_type"], "RuntimeError")
        self.assertIn("file", event)
        self.assertNotIn("private-secret", str(event))


@override_settings(ROOT_URLCONF=__name__, DEBUG=False)
class RealJwtClientResolutionTest(TestCase):
    def test_stale_and_multiple_client_claims_are_not_logged(self):
        from clientes.models import Cliente

        user = User.objects.create_user("client-user", password="test")
        first = Cliente.objects.create()
        second = Cliente.objects.create()
        first.usuarios.add(user)
        second.usuarios.add(user)
        token = AccessToken.for_user(user)
        token["cliente"] = 999999
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        with patch("rkp_platform.observability.logger.log") as emitted:
            response = client.post("/probe/ok/", {}, format="json")
        self.assertEqual(response.status_code, 201)
        self.assertIsNone(
            emitted.call_args.kwargs["extra"]["http_event"]["client_id"]
        )

    def test_authorized_object_uses_resolved_client_over_stale_claim(self):
        from clientes.models import Cliente
        from instrumentos.models import (
            Instrumento, InstrumentoDoCliente, TipoInstrumento,
        )

        user = User.objects.create_user("linked-user", password="test")
        group, _ = Group.objects.get_or_create(name="gerente")
        user.groups.add(group)
        cliente = Cliente.objects.create()
        cliente.usuarios.add(user)
        tipo = TipoInstrumento.objects.create(descricao="Teste")
        base = Instrumento.objects.create(tipo_de_instrumento=tipo)
        linked = InstrumentoDoCliente.objects.create(
            cliente=cliente, instrumento=base, tag="T-1",
        )
        token = AccessToken.for_user(user)
        token["cliente"] = 999999
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        with patch("rkp_platform.observability.logger.log") as emitted:
            response = client.patch(
                f"/instrumentos/{linked.id}/",
                {"normativos": [{"nome": []}]}, format="json",
            )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            emitted.call_args.kwargs["extra"]["http_event"]["client_id"],
            cliente.id,
        )
