from rest_framework.permissions import BasePermission, SAFE_METHODS

from .models import Cliente


class NivelPermission(BasePermission):
    def has_permission(self, request, view):
        user = request.user
        if not user.is_authenticated:
            return False
        if user.is_staff:
            return True

        method = request.method
        if method in SAFE_METHODS:
            groups = {"gerente", "registrador", "observador"}
        elif method == "POST":
            groups = {"gerente", "registrador"}
        elif method in {"PUT", "PATCH", "DELETE"}:
            groups = {"gerente"}
        else:
            return False
        return user.groups.filter(name__in=groups).exists()

    def has_object_permission(self, request, view, obj):
        if request.user.is_staff:
            return True

        user_cliente = request.user.clientes.first()
        if isinstance(obj, Cliente):
            return obj.id == user_cliente.id if user_cliente else False

        if hasattr(obj, "cliente_id"):
            return obj.cliente_id == user_cliente.id if user_cliente else False

        if hasattr(obj, "_meta") and obj._meta.model_name == "instrumento":
            if user_cliente:
                from instrumentos.models import InstrumentoBaseCliente

                return InstrumentoBaseCliente.objects.filter(
                    instrumento=obj,
                    cliente=user_cliente,
                    ativo=True,
                ).exists()
            return False
        return False
