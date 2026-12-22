import logging
from datetime import date, datetime, timedelta

from boto3.exceptions import Boto3Error
from botocore.exceptions import BotoCoreError, ClientError
from celery import current_app
from django.http import FileResponse, HttpResponse
from django.utils import timezone
from rest_framework import filters, permissions, viewsets, status
from django.core.paginator import Paginator, EmptyPage, PageNotAnInteger
from rest_framework.decorators import action
from .models import (
    Setor, 
    Instrumento, 
    InstrumentoDoCliente, 
    InstrumentoBaseCliente,
    Calibracao, 
    Anexo, 
    Certificado, 
    Normativo, 
    MovimentacaoInstrumento,
    PontoDeCalibracao,
    CriterioAceitacao,
    TipoInstrumento,
    InstrumentExportJob,
)
from .services import (
    annotate_matched_calibration,
    annotate_numero_ultimo_certificado,
    deduplicar_normativos,
    expire_instrument_export_job,
    get_instrument_export_storage,
    get_or_create_normativo_cliente,
    user_can_access_instrument_export_job,
)
from .serializers import (
    InstrumentoDoClienteWriteSerializer,
    InstrumentoReadSerializer,
    InstrumentoWriteSerializer,
    InstrumentoBaseClienteSerializer,
    CalibracaoReadSerializer,
    CalibracaoWriteSerializer,
    InstrumentoDoClienteReadSerializer,
    AnexoSerializer,
    CertificadoSerializer,
    SetorSerializer,
    InstrumentoDoClienteReadAdminSerializer,
    InstrumentoDoClienteWriteAdminSerializer,
    NormativoSerializer,
    ChecagemReadSerializer,
    ChecagemWriteSerializer,
    InstrumentoDoClienteListReadSerializer,
    TipoInstrumentoSerializer,
    InstrumentExportRequestSerializer,
)
from .admin import InstrumentoExportResource, RelatorioMovimentacoesResource
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import response
from .filters import (
    CalibracaoFilter,
    InstrumentoDoClienteFilter,
    apply_instrument_export_filters,
)
from rest_framework.pagination import PageNumberPagination
from openpyxl import Workbook
import re
from django.db.models import Q
from django.db import transaction, IntegrityError
from clientes.permissions import NivelPermission
from rkp_platform.pagination import CustomPagination
from rkp_platform.observability import record_client_id, safe_traceback
from django.db.models import Count
from rest_framework.decorators import action
from rest_framework import response, status
from rest_framework.exceptions import PermissionDenied, NotFound
from django.db.models import Prefetch
from rest_framework import pagination
from clientes.models import Cliente
from .constants import (
    ASYNC_EXPORT_THRESHOLD,
    INSTRUMENT_EXPORT_ERROR_MESSAGE,
    INSTRUMENT_EXPORT_TTL_HOURS,
    MAX_EXPORT_ITEMS,
)
from .tasks import generate_instrument_export


logger = logging.getLogger(__name__)

FILE_STORAGE_EXCEPTIONS = (Boto3Error, BotoCoreError, ClientError, OSError)
FILE_STORAGE_ERROR_RESPONSE = {
    "error": "file_storage_error",
    "message": "Erro de armazenamento de arquivos.",
}
INSTRUMENT_EXPORT_UNAVAILABLE_RESPONSE = {
    "detail": "Este relatório não está mais disponível. Gere uma nova exportação."
}


class InstrumentoPagination(CustomPagination):
    max_page_size = MAX_EXPORT_ITEMS


def file_storage_error_response(
    exc, *, operation, calibracao_id, certificado_id=None, request_id=None
):
    safe_certificate_id = None
    if type(certificado_id) is int:
        safe_certificate_id = certificado_id
    elif isinstance(certificado_id, str) and re.fullmatch(
        r"[1-9][0-9]{0,17}", certificado_id
    ):
        safe_certificate_id = int(certificado_id)
    logger.error(
        "File storage failure operation=%s calibracao_id=%s "
        "certificado_id=%s request_id=%s traceback=%s",
        operation,
        calibracao_id,
        safe_certificate_id,
        request_id,
        safe_traceback(exc),
    )
    return response.Response(
        FILE_STORAGE_ERROR_RESPONSE,
        status=status.HTTP_503_SERVICE_UNAVAILABLE,
    )


def _is_missing_export_file_error(exc):
    if isinstance(exc, FileNotFoundError):
        return True
    if isinstance(exc, ClientError):
        error_code = str(exc.response.get("Error", {}).get("Code", ""))
        return error_code in {"404", "NoSuchKey", "NotFound"}
    return False


class InstrumentoDoClienteViewSet(viewsets.ModelViewSet):
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [filters.SearchFilter, DjangoFilterBackend]
    filterset_class = InstrumentoDoClienteFilter
    search_fields = [
        "tag",
        "instrumento__tipo_de_instrumento__descricao",
        "instrumento__tipo_de_instrumento__modelo",
        "instrumento__tipo_de_instrumento__fabricante",
        "normativos__nome",
        "calibracoes__certificados__numero",
    ]
    cliente_field = "cliente"
    permission_classes = [NivelPermission]
    pagination_class = InstrumentoPagination

    def get_object(self):
        obj = super().get_object()
        record_client_id(self.request, obj.cliente_id)
        return obj

    def perform_create(self, serializer):
        obj = serializer.save()
        record_client_id(self.request, obj.cliente_id)

    def get_serializer_class(self, *args, **kwargs):
        user = self.request.user

        if self.action == 'list':
            return (
                InstrumentoDoClienteReadAdminSerializer
                if user.is_staff
                else InstrumentoDoClienteListReadSerializer
            )

        if self.action == 'retrieve':
            return (
                InstrumentoDoClienteReadAdminSerializer
                if user.is_staff
                else InstrumentoDoClienteReadSerializer
            )

        return (
            InstrumentoDoClienteWriteAdminSerializer
            if user.is_staff
            else InstrumentoDoClienteWriteSerializer
        )

    def get_queryset(self):
        # Optimize with select_related and prefetch_related for search fields
        queryset = annotate_matched_calibration(
            annotate_numero_ultimo_certificado(
                InstrumentoDoCliente.objects.select_related(
                    'instrumento__tipo_de_instrumento',
                    'cliente',
                    'setor',
                    'frequencia_calibracao',
                    'frequencia_checagem',
                ).prefetch_related('normativos')
            ),
            self.request.query_params.get("search"),
        )
        
        if self.request.method == 'DELETE':
            return queryset

        if self.request.user.is_staff:
            client = self.request.query_params.get("client")
            if client:
                queryset = queryset.filter(cliente_id=client)

        else:
            queryset = queryset.filter(cliente__usuarios=self.request.user)

        proposta_id = self.request.query_params.get("proposta")
        if proposta_id:
            queryset = queryset.exclude(propostas__id=proposta_id)

        return queryset.order_by('-id')
    

    def update(self, request, *args, **kwargs):
        partial = False
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        return response.Response(status=status.HTTP_204_NO_CONTENT)

    def partial_update(self, request, *args, **kwargs):
        partial = True
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        return response.Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=False, methods=["post"])
    def exportar(self, request, pk=None):
        payload = InstrumentExportRequestSerializer(data=request.data)
        if not payload.is_valid():
            return response.Response(
                {"detail": payload.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )

        selection = payload.validated_data["selection"]
        campos_selecionados = payload.validated_data["campos_selecionados"]
        request_id = payload.validated_data.get("request_id")

        if request_id:
            existing_job = InstrumentExportJob.objects.filter(
                requested_by=request.user,
                request_id=request_id,
            ).first()
            if existing_job:
                if not user_can_access_instrument_export_job(request.user, existing_job):
                    return response.Response(status=status.HTTP_404_NOT_FOUND)
                if (
                    existing_job.status != InstrumentExportJob.Status.EXPIRED
                    and existing_job.expires_at <= timezone.now()
                ):
                    expire_instrument_export_job(existing_job)
                return response.Response(
                    self._instrument_export_job_payload(existing_job),
                    status=status.HTTP_202_ACCEPTED,
                )

        authorized_queryset = self.get_queryset()

        if selection["mode"] == "manual":
            instrumentos_filtrados = authorized_queryset.filter(
                id__in=selection["ids"]
            ).distinct()
            matched_count = instrumentos_filtrados.count()
            export_ids = list(
                instrumentos_filtrados.order_by("-id").values_list(
                    "id", flat=True
                )
            )
        else:
            instrumentos_filtrados = apply_instrument_export_filters(
                authorized_queryset,
                selection["filters"],
            )
            matched_count = instrumentos_filtrados.count()
            export_ids = list(
                instrumentos_filtrados.order_by("-id").values_list(
                    "id", flat=True
                )[:MAX_EXPORT_ITEMS]
            )

        exported_count = len(export_ids)
        limit_applied = matched_count > MAX_EXPORT_ITEMS
        should_run_async = (
            selection["mode"] == "all_filtered"
            or len(selection.get("ids", [])) > ASYNC_EXPORT_THRESHOLD
        )

        if should_run_async:
            client_ids = list(
                authorized_queryset.filter(id__in=export_ids)
                .order_by()
                .values_list("cliente_id", flat=True)
                .distinct()
            )
            filters_snapshot = {
                key: value.isoformat()
                if isinstance(value, (date, datetime))
                else value
                for key, value in selection.get("filters", {}).items()
            }
            try:
                job = InstrumentExportJob.objects.create(
                    requested_by=request.user,
                    cliente_id=client_ids[0] if len(client_ids) == 1 else None,
                    client_ids=client_ids,
                    matched_count=matched_count,
                    exported_count=exported_count,
                    limit_applied=limit_applied,
                    selected_fields=campos_selecionados,
                    selection_mode=selection["mode"],
                    filters_snapshot=filters_snapshot,
                    instrument_ids=export_ids,
                    request_id=request_id,
                    expires_at=timezone.now() + timedelta(
                        hours=INSTRUMENT_EXPORT_TTL_HOURS
                    ),
                )
            except IntegrityError:
                if not request_id:
                    raise
                job = InstrumentExportJob.objects.get(
                    requested_by=request.user,
                    request_id=request_id,
                )
                if not user_can_access_instrument_export_job(request.user, job):
                    return response.Response(status=status.HTTP_404_NOT_FOUND)
                return response.Response(
                    self._instrument_export_job_payload(job),
                    status=status.HTTP_202_ACCEPTED,
                )

            task_name = generate_instrument_export.name
            if task_name not in current_app.tasks:
                job.status = InstrumentExportJob.Status.FAILED
                job.error_message = INSTRUMENT_EXPORT_ERROR_MESSAGE
                job.finished_at = timezone.now()
                job.save(update_fields=("status", "error_message", "finished_at"))
                return response.Response(
                    {"detail": "O serviço de exportação está indisponível."},
                    status=status.HTTP_503_SERVICE_UNAVAILABLE,
                )

            try:
                task = generate_instrument_export.apply_async(args=[str(job.id)])
                job.celery_task_id = task.id
                job.save(update_fields=("celery_task_id",))
            except Exception as exc:
                logger.error(
                    "Failed to queue instrument export job %s "
                    "request_id=%s traceback=%s",
                    job.id,
                    getattr(request, "request_id", None),
                    safe_traceback(exc),
                )
                job.status = InstrumentExportJob.Status.FAILED
                job.error_message = INSTRUMENT_EXPORT_ERROR_MESSAGE
                job.finished_at = timezone.now()
                job.save(update_fields=("status", "error_message", "finished_at"))
                return response.Response(
                    {"detail": "Não foi possível iniciar a exportação."},
                    status=status.HTTP_503_SERVICE_UNAVAILABLE,
                )

            return response.Response(
                self._instrument_export_job_payload(job),
                status=status.HTTP_202_ACCEPTED,
            )

        instrumentos_exportados = authorized_queryset.filter(
            id__in=export_ids
        ).order_by("-id")
        resource = InstrumentoExportResource(campos_selecionados=campos_selecionados)
        dataset = resource.export(queryset=instrumentos_exportados)
        csv_content = dataset.csv
        csv_response = response.Response(csv_content, content_type="text/csv")
        csv_response[
            "Content-Disposition"
        ] = 'attachment; filename="instrumentos_exportados.csv"'
        csv_response["X-Matched-Count"] = str(matched_count)
        csv_response["X-Exported-Count"] = str(exported_count)
        csv_response["X-Export-Limit-Applied"] = str(limit_applied).lower()
        return csv_response

    def _get_instrument_export_job(self, request, job_id):
        job = InstrumentExportJob.objects.select_related(
            "requested_by", "cliente"
        ).filter(id=job_id).first()
        if not job or not user_can_access_instrument_export_job(request.user, job):
            return None
        if (
            job.status != InstrumentExportJob.Status.EXPIRED
            and job.expires_at <= timezone.now()
        ):
            expire_instrument_export_job(job)
        return job

    def _instrument_export_job_payload(self, job):
        status_url = f"/instrumentos/exportacoes/{job.id}/"
        data = {
            "job_id": str(job.id),
            "status": job.status,
            "matched_count": job.matched_count,
            "exported_count": job.exported_count,
            "limit_applied": job.limit_applied,
            "status_url": status_url,
            "expires_at": job.expires_at,
        }
        if job.status == InstrumentExportJob.Status.COMPLETED:
            data["download_url"] = f"{status_url}download/"
        elif job.status == InstrumentExportJob.Status.FAILED:
            data["error"] = job.error_message or INSTRUMENT_EXPORT_ERROR_MESSAGE
        return data

    @action(
        detail=False,
        methods=["get"],
        url_path=r"exportacoes/(?P<job_id>[0-9a-f-]+)",
    )
    def exportacao_status(self, request, job_id=None):
        job = self._get_instrument_export_job(request, job_id)
        if not job:
            return response.Response(status=status.HTTP_404_NOT_FOUND)
        return response.Response(self._instrument_export_job_payload(job))

    @action(
        detail=False,
        methods=["get"],
        url_path=r"exportacoes/(?P<job_id>[0-9a-f-]+)/download",
    )
    def exportacao_download(self, request, job_id=None):
        job = self._get_instrument_export_job(request, job_id)
        if not job:
            return response.Response(status=status.HTTP_404_NOT_FOUND)
        if job.status == InstrumentExportJob.Status.EXPIRED:
            return response.Response(
                INSTRUMENT_EXPORT_UNAVAILABLE_RESPONSE,
                status=status.HTTP_410_GONE,
            )
        if job.status != InstrumentExportJob.Status.COMPLETED:
            return response.Response(
                {"detail": "O relatório ainda não está disponível."},
                status=status.HTTP_409_CONFLICT,
            )

        storage = get_instrument_export_storage()
        try:
            if not job.file_name or not storage.exists(job.file_name):
                expire_instrument_export_job(job)
                return response.Response(
                    INSTRUMENT_EXPORT_UNAVAILABLE_RESPONSE,
                    status=status.HTTP_410_GONE,
                )
            export_file = storage.open(job.file_name, "rb")
        except FILE_STORAGE_EXCEPTIONS as exc:
            if _is_missing_export_file_error(exc):
                expire_instrument_export_job(job)
                return response.Response(
                    INSTRUMENT_EXPORT_UNAVAILABLE_RESPONSE,
                    status=status.HTTP_410_GONE,
                )
            logger.error(
                "Failed to open instrument export file for job %s "
                "request_id=%s traceback=%s",
                job.id,
                getattr(request, "request_id", None),
                safe_traceback(exc),
            )
            return response.Response(
                FILE_STORAGE_ERROR_RESPONSE,
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        return FileResponse(
            export_file,
            as_attachment=True,
            filename="instrumentos_exportados.csv",
            content_type="text/csv",
        )
    
    @action(detail=True, methods=["get"])
    def exportar_movimentacoes(self, request, pk=None):
        resource = RelatorioMovimentacoesResource()
        dataset = resource.export(instrumento_id=pk)

        resp = HttpResponse(
            dataset.export("csv"),
            content_type="text/csv"
        )
        resp["Content-Disposition"] = f'attachment; filename="relatorio_movimentacoes_{pk}.csv"'
        return resp

    @action(
        detail=True,
        methods=["delete"],
        url_path=r"normativos/(?P<normativo_id>[^/.]+)",
    )
    def remover_normativo(self, request, pk=None, normativo_id=None):
        instrumento = self.get_object()
        normativo = Normativo.objects.filter(id=normativo_id).first()

        if not normativo:
            return response.Response(
                {"detail": "Normativo não encontrado."},
                status=status.HTTP_404_NOT_FOUND,
            )

        if not instrumento.normativos.filter(id=normativo.id).exists():
            return response.Response(
                {"detail": "Normativo não está associado a este instrumento."},
                status=status.HTTP_404_NOT_FOUND,
            )

        instrumento.normativos.remove(normativo)
        return response.Response(status=status.HTTP_204_NO_CONTENT)

    @action(
        detail=True,
        methods=["delete"],
        url_path=r"pontos-calibracao/(?P<ponto_id>[^/.]+)",
    )
    def remover_ponto_calibracao(self, request, pk=None, ponto_id=None):
        instrumento = self.get_object()
        ponto = PontoDeCalibracao.objects.filter(
            id=ponto_id,
            instrumento=instrumento,
        ).first()

        if not ponto:
            return response.Response(
                {"detail": "Ponto de calibração não encontrado para este instrumento."},
                status=status.HTTP_404_NOT_FOUND,
            )

        ponto.delete()
        return response.Response(status=status.HTTP_204_NO_CONTENT)

    @action(
        detail=True,
        methods=["delete"],
        url_path=r"criterios-aceitacao/(?P<criterio_id>[^/.]+)",
    )
    def remover_criterio_aceitacao(self, request, pk=None, criterio_id=None):
        instrumento = self.get_object()
        criterio = CriterioAceitacao.objects.filter(
            id=criterio_id,
            instrumento=instrumento,
        ).first()

        if not criterio:
            return response.Response(
                {"detail": "Critério de aceitação não encontrado para este instrumento."},
                status=status.HTTP_404_NOT_FOUND,
            )

        criterio.delete()
        return response.Response(status=status.HTTP_204_NO_CONTENT)
       
    @action(detail=True, methods=["patch"])
    def mudar_posicao(self, request, pk=None):
        instrumento = self.get_object()
        nova_posicao = request.data.get("nova_posicao")
        antiga_posicao = instrumento.posicao

        if nova_posicao not in dict(InstrumentoDoCliente.Posicao.choices):
            return response.Response({"erro": "Posição inválida"}, status=status.HTTP_400_BAD_REQUEST)

        if antiga_posicao != nova_posicao:
            MovimentacaoInstrumento.objects.create(
                instrumento=instrumento,
                nova_posicao=nova_posicao,
                usuario_alteracao=request.user,
                antiga_posicao=antiga_posicao,
            )

        instrumento.posicao = nova_posicao
        instrumento.save()

        return response.Response({
            "mensagem": "Posição atualizada com sucesso",
            "nova_posicao": nova_posicao,
            "instrumento_id": instrumento.id,
        })
    
    def _next_version_tag(self, tag: str) -> str:
        base = re.sub(r"-v\d+$", "", tag, flags=re.IGNORECASE)

        existing = set(
            InstrumentoDoCliente.objects.filter(
                Q(tag=base) | Q(tag__istartswith=f"{base}-v")
            ).values_list("tag", flat=True)
        )

        max_v = 1 if base in existing else 0
        pat = re.compile(rf"^{re.escape(base)}-v(\d+)$", re.IGNORECASE)
        for t in existing:
            m = pat.match(t)
            if m:
                max_v = max(max_v, int(m.group(1)))

        return f"{base}-v{max_v + 1}"

    @action(detail=True, methods=["post"])
    def duplicar(self, request, pk=None):
        original = self.get_object()

        new_tag = self._next_version_tag(original.tag or "")

        normativos_qs = original.normativos.all()
        pontos_qs = list(PontoDeCalibracao.objects.filter(instrumento=original))
        criterios_qs = list(CriterioAceitacao.objects.filter(instrumento=original))

        try:
            with transaction.atomic():
                new_inst = InstrumentoDoCliente()
                for field in original._meta.fields:
                    if field.primary_key or getattr(field, "auto_created", False):
                        continue
                    if field.unique and field.name != "tag":
                        continue
                    setattr(new_inst, field.name, getattr(original, field.name))

                new_inst.tag = new_tag
                new_inst.save()

                new_inst.normativos.set(normativos_qs)

                for ponto in pontos_qs:
                    ponto.pk = None
                    ponto.instrumento = new_inst
                    ponto.save()

                for criterio in criterios_qs:
                    criterio.pk = None
                    criterio.instrumento = new_inst
                    criterio.save()
                
            ser = self.get_serializer(new_inst)
            return response.Response(ser.data, status=status.HTTP_201_CREATED)

        except IntegrityError as e:
            return response.Response(
                {"error": "IntegrityError ao duplicar: " + str(e)},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except Exception as e:
            return response.Response(
                {"error": "Erro ao duplicar: " + str(e)},
                status=status.HTTP_400_BAD_REQUEST,
            )


class InstrumentoViewSet(viewsets.ModelViewSet):
    filter_backends = [filters.SearchFilter]
    search_fields = [
        "maximo",
        "minimo",
        "unidade",
        "tipo_de_instrumento__descricao",
        "tipo_de_instrumento__modelo",
        "tipo_de_instrumento__fabricante",
    ]
    cliente_field = "cliente"
    permission_classes = [NivelPermission]
    pagination_class = CustomPagination

    def get_queryset(self):
        # Optimize with select_related for tipo_de_instrumento (used in search_fields)
        queryset = Instrumento.objects.select_related('tipo_de_instrumento')
        cliente_id = self.request.query_params.get('cliente_id')

        # Optimize cliente filtering with join instead of subquery
        if not self.request.user.is_staff:
            try:
                cliente = self.request.user.clientes.first()
                if cliente:
                    # Use join instead of values_list + filter(id__in=...)
                    queryset = queryset.filter(
                        clientes_acesso__cliente=cliente,
                        clientes_acesso__ativo=True
                    ).distinct()
                else:
                    queryset = queryset.none()
            except Exception:
                logger.error(
                    "instrument_base_filter_failed request_id=%s",
                    getattr(self.request, "request_id", None),
                )
                queryset = queryset.none()
        else:
            if cliente_id:
                try:
                    # Use join instead of values_list + filter(id__in=...)
                    queryset = queryset.filter(
                        clientes_acesso__cliente_id=cliente_id,
                        clientes_acesso__ativo=True
                    ).distinct()
                except Exception:
                    logger.error(
                        "instrument_base_client_filter_failed request_id=%s",
                        getattr(self.request, "request_id", None),
                    )
                    queryset = queryset.none()

        # Always return ordered queryset - SearchFilter will handle the search
        return queryset.order_by('tipo_de_instrumento__descricao', 'id')

    def get_object(self):
        obj = super().get_object()
        
        if not self.request.user.is_staff:
            try:
                cliente = self.request.user.clientes.first()
                if cliente:
                    has_access = InstrumentoBaseCliente.objects.filter(
                        instrumento=obj,
                        cliente=cliente,
                        ativo=True
                    ).exists()
                    
                    if not has_access:
                        raise PermissionDenied(
                            "Você não tem acesso a este instrumento"
                        )
            except PermissionDenied:
                raise PermissionDenied(
                    "Erro ao verificar acesso ao instrumento"
                )
            except Exception:
                logger.error(
                    "instrument_base_access_check_failed request_id=%s",
                    getattr(self.request, "request_id", None),
                )
                raise PermissionDenied(
                    "Erro ao verificar acesso ao instrumento"
                )
        else:
            cliente_id = self.request.query_params.get('cliente_id')
            if cliente_id:
                try:
                    from clientes.models import Cliente
                    cliente = Cliente.objects.get(id=cliente_id)
                    instrumento_base_cliente = InstrumentoBaseCliente.objects.filter(
                        instrumento=obj,
                        cliente=cliente,
                        ativo=True
                    ).first()
                    
                    if instrumento_base_cliente:
                        return instrumento_base_cliente
                    else:
                        raise NotFound("Instrumento não encontrado para este cliente")
                except Cliente.DoesNotExist:
                    raise NotFound("Cliente não encontrado")
                except NotFound:
                    raise NotFound("Erro ao buscar instrumento do cliente")
                except Exception:
                    logger.error(
                        "instrument_base_client_lookup_failed request_id=%s",
                        getattr(self.request, "request_id", None),
                    )
                    raise NotFound("Erro ao buscar instrumento do cliente")
        
        return obj

    def get_serializer_class(self, *args, **kwargs):
        if self.action in ['list', 'retrieve']:
            if hasattr(self, 'get_object'):
                try:
                    obj = self.get_object()
                    if isinstance(obj, InstrumentoBaseCliente):
                        return InstrumentoBaseClienteSerializer
                except:
                    pass
            return InstrumentoReadSerializer
        return InstrumentoWriteSerializer

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        
        try:
            if request.user.is_staff:
                cliente_id = request.data.get('cliente')
                cliente = Cliente.objects.get(id=cliente_id) if cliente_id else None
            else:
                cliente = request.user.clientes.first()
            if cliente:
                record_client_id(request, cliente.id)
                InstrumentoBaseCliente.objects.get_or_create(
                    instrumento=serializer.instance,
                    cliente=cliente,
                    defaults={'ativo': True}
                )
        except Exception:
            logger.error(
                "instrument_base_client_association_failed request_id=%s",
                getattr(request, "request_id", None),
            )

        read_serializer = InstrumentoReadSerializer(serializer.instance, context={'request': request})
        return response.Response(read_serializer.data, status=status.HTTP_201_CREATED)

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop('partial', False)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)

        if not request.user.is_staff:
            try:
                cliente = request.user.clientes.first()
                if cliente:
                    InstrumentoBaseCliente.objects.get_or_create(
                        instrumento=serializer.instance,
                        cliente=cliente,
                        defaults={'ativo': True}
                    )
            except Exception:
                logger.error(
                    "instrument_base_client_update_failed request_id=%s",
                    getattr(request, "request_id", None),
                )

        read_serializer = InstrumentoReadSerializer(serializer.instance, context={'request': request})
        return response.Response(read_serializer.data)

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        
        if not request.user.is_staff:
            try:
                cliente = request.user.clientes.first()
                if cliente:
                    deleted_count, _ = InstrumentoBaseCliente.objects.filter(
                        instrumento=instance,
                        cliente=cliente
                    ).delete()
                    
                    if deleted_count > 0:
                        return response.Response(status=status.HTTP_204_NO_CONTENT)
                    else:
                        return response.Response(status=status.HTTP_404_NOT_FOUND)
            except Exception:
                logger.error(
                    "instrument_base_client_remove_failed request_id=%s",
                    getattr(request, "request_id", None),
                )
                return response.Response(
                    {'detail': 'Erro ao remover instrumento'},
                    status=status.HTTP_500_INTERNAL_SERVER_ERROR
                )
        
        self.perform_destroy(instance)
        return response.Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=['post'], permission_classes=[permissions.IsAuthenticated])
    def assign_to_client(self, request, pk=None):
        """
        Assign this instrument to a client (staff only)
        """
        if not request.user.is_staff:
            return response.Response(
                {'detail': 'Only staff can assign instruments to clients'},
                status=status.HTTP_403_FORBIDDEN
            )
        instrument = self.get_object()
        cliente_id = request.data.get('cliente_id')
        
        if not cliente_id:
            return response.Response(
                {'detail': 'cliente_id is required'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        try:
            from clientes.models import Cliente
            cliente = Cliente.objects.get(id=cliente_id)
            
            instrumento_base_cliente, created = InstrumentoBaseCliente.objects.get_or_create(
                instrumento=instrument,
                cliente=cliente,
                defaults={'ativo': True}
            )
            
            if created:
                return response.Response(
                    {'detail': f'Instrument assigned to {cliente.empresa.razao_social}'},
                    status=status.HTTP_201_CREATED
                )
            else:
                return response.Response(
                    {'detail': f'Instrument already assigned to {cliente.empresa.razao_social}'},
                    status=status.HTTP_200_OK
                )
                
        except Cliente.DoesNotExist:
            return response.Response(
                {'detail': 'Client not found'},
                status=status.HTTP_404_NOT_FOUND
            )
        except Exception as e:
            return response.Response(
                {'detail': f'Error assigning instrument: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @action(detail=True, methods=['delete'], permission_classes=[permissions.IsAuthenticated])
    def unassign_from_client(self, request, pk=None):
        """
        Remove this instrument from a client (staff only)
        """
        if not request.user.is_staff:
            return response.Response(
                {'detail': 'Only staff can unassign instruments from clients'},
                status=status.HTTP_403_FORBIDDEN
            )
        
        instrument = self.get_object()
        cliente_id = request.data.get('cliente_id')
        
        if not cliente_id:
            return response.Response(
                {'detail': 'cliente_id is required'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        try:
            deleted_count, _ = InstrumentoBaseCliente.objects.filter(
                instrumento=instrument,
                cliente_id=cliente_id
            ).delete()
            
            if deleted_count > 0:
                return response.Response(
                    {'detail': 'Instrument unassigned from client'},
                    status=status.HTTP_200_OK
                )
            else:
                return response.Response(
                    {'detail': 'No assignment found'},
                    status=status.HTTP_404_NOT_FOUND
                )
                
        except Exception as e:
                return response.Response(
                {'detail': f'Error unassigning instrument: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @action(detail=True, methods=['get'], permission_classes=[permissions.IsAuthenticated])
    def assigned_clients(self, request, pk=None):
        """
        Get all clients assigned to this instrument (staff only)
        """
        if not request.user.is_staff:
            return response.Response(
                {'detail': 'Only staff can view assigned clients'},
                status=status.HTTP_403_FORBIDDEN
            )
        
        instrument = self.get_object()
        assigned_clients = InstrumentoBaseCliente.objects.filter(
            instrumento=instrument
        ).select_related('cliente__empresa')
        
        clients_data = []
        for assignment in assigned_clients:
            clients_data.append({
                'id': assignment.cliente.id,
                'empresa': assignment.cliente.empresa.razao_social,
                'ativo': assignment.ativo,
                'data_criacao': assignment.data_criacao
            })
        
        return response.Response({
            'instrumento_id': instrument.id,
            'assigned_clients': clients_data
        })

    @action(detail=True, methods=['post'], permission_classes=[permissions.IsAuthenticated])
    def remove_from_client(self, request, pk=None):
        instrument = self.get_object()
        
        try:
            if request.user.is_staff:
                cliente_id = request.data.get('cliente')
                cliente = Cliente.objects.get(id=cliente_id) if cliente_id else None
            else:
                cliente = request.user.clientes.first()
            
            if not cliente:
                return response.Response(
                    {'detail': 'Cliente não encontrado'},
                    status=status.HTTP_404_NOT_FOUND
                )
            
            deleted_count, _ = InstrumentoBaseCliente.objects.filter(
                instrumento=instrument,
                cliente=cliente
            ).delete()
            
            if deleted_count > 0:
                return response.Response(status=status.HTTP_204_NO_CONTENT)
            else:
                return response.Response(status=status.HTTP_404_NOT_FOUND)
                
        except Exception:
            logger.error(
                "instrument_remove_from_client_failed request_id=%s",
                getattr(request, "request_id", None),
            )
            return response.Response(
                {'detail': 'Erro ao remover instrumento'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )


class CalibracaoViewSet(viewsets.ModelViewSet):
    filter_backends = [DjangoFilterBackend]
    filterset_class = CalibracaoFilter
    cliente_field = "cliente"
    permission_classes = [NivelPermission]

    def get_serializer_class(self, *args, **kwargs):
        checagem = self.request.query_params.get("checagem")
        is_read = self.action in ["list", "retrieve"]
        if checagem == "true":
            return ChecagemReadSerializer if is_read else ChecagemWriteSerializer

        return CalibracaoReadSerializer if is_read else CalibracaoWriteSerializer

    def get_queryset(self):
        qs = Calibracao.objects.all()

        if self.request.method == "GET" and not self.kwargs.get("pk"):
            instrumento = self.request.query_params.get("instrumento")
            checagem = self.request.query_params.get("checagem")
            if instrumento:
                qs = qs.filter(instrumento_id=instrumento, checagem=True if checagem == "true" else False)
            else:
                qs = Calibracao.objects.none()
        return qs
    
    def create(self, request, *args, **kwargs):
        data = request.data.copy()

        checagem = data.get("checagem")
        if isinstance(checagem, str):
            data["checagem"] = checagem.lower() == "true"

        serializer = self.get_serializer(data=data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        return response.Response(serializer.data, status=status.HTTP_201_CREATED)
    
    @action(detail=True, methods=["post"])
    def adicionar_certificado(self, request, pk=None):
        calibracao = self.get_object()
        numero_certificado = request.data.get("numero", None)
        arquivo = request.data.get("arquivo", None)

        certificado_instance = Certificado.objects.filter(
            numero=numero_certificado, calibracao=calibracao
        )
        if not certificado_instance.exists():
            try:
                certificado = Certificado.objects.create(
                    numero=numero_certificado,
                    calibracao_id=calibracao.id,
                    arquivo=arquivo,
                )
                certificado_data = CertificadoSerializer(certificado).data
            except FILE_STORAGE_EXCEPTIONS as exc:
                return file_storage_error_response(
                    exc,
                    operation="adicionar_certificado",
                    calibracao_id=calibracao.id,
                    request_id=getattr(request, "request_id", None),
                )
            return response.Response(
                certificado_data,
                status=status.HTTP_201_CREATED,
            )
        return response.Response(
            {"message": "Certificado já existe."}, status=status.HTTP_200_OK
        )
       

    @action(detail=False, methods=["patch"])
    def anexar(self, request, pk=None):
        certificado_id = request.data.get("certificado", None)
        anexo = request.data.get("anexo", None)
        if anexo:
            anexo_instance = Anexo.objects.filter(
                anexo=anexo, certificado_id=certificado_id
            )
            if not anexo_instance.exists():
                try:
                    anexo = Anexo.objects.create(
                        anexo=anexo,
                        certificado_id=certificado_id,
                    )
                    anexo_data = AnexoSerializer(anexo).data
                except FILE_STORAGE_EXCEPTIONS as exc:
                    return file_storage_error_response(
                        exc,
                        operation="anexar_certificado",
                        calibracao_id=None,
                        certificado_id=certificado_id,
                        request_id=getattr(request, "request_id", None),
                    )
                return response.Response(
                    anexo_data, status=status.HTTP_201_CREATED
                )
            return response.Response(
                {"message": "Arquivo ja anexado"}, status=status.HTTP_200_OK
            )
        else:
            return response.Response(
                {"message": "Faltou o arquivo para anexar"},
                status=status.HTTP_400_BAD_REQUEST,
            )

    @action(detail=True, methods=["post"])
    def apagar_certificado(self, request, pk=None):
        id_certificado = request.data.get("id", None)
        if id_certificado:
            certificado_instance = Certificado.objects.filter(id=id_certificado)
            if not certificado_instance.exists():
                return response.Response(
                    {"message": "Certificado não existe"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            certificado_instance.delete()
            return response.Response(
                {"message": "Certificado removido!"}, status=status.HTTP_200_OK
            )
        else:
            return response.Response(
                {"message": "Faltou o id."}, status=status.HTTP_400_BAD_REQUEST
            )

    @action(detail=True, methods=["post", "patch"])
    def atualizar_certificado(self, request, pk=None):
        """
        Update an existing certificate's numero and/or arquivo.
        Accepts multipart/form-data: certificado_id, numero, arquivo (file).
        When arquivo is provided: deletes old file from storage, saves new file.
        """
        calibracao = self.get_object()
        certificado_id = request.data.get("certificado_id") or request.POST.get("certificado_id")
        numero = request.data.get("numero") or request.POST.get("numero")
        arquivo = request.FILES.get("arquivo") or request.data.get("arquivo")

        if not certificado_id:
            return response.Response(
                {"detail": "certificado_id é obrigatório."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            certificado = Certificado.objects.get(id=certificado_id, calibracao=calibracao)
        except Certificado.DoesNotExist:
            return response.Response(
                {"detail": "Certificado não encontrado ou não pertence a esta calibração."},
                status=status.HTTP_404_NOT_FOUND,
            )

        update_fields = []

        try:
            if numero is not None:
                certificado.numero = str(numero).strip() if str(numero).strip() else None
                update_fields.append("numero")

            if arquivo:
                if certificado.arquivo:
                    certificado.arquivo.delete(save=False)
                certificado.arquivo = arquivo
                update_fields.append("arquivo")

            if update_fields:
                certificado.save(update_fields=update_fields)

            certificado_data = CertificadoSerializer(certificado).data
        except FILE_STORAGE_EXCEPTIONS as exc:
            return file_storage_error_response(
                exc,
                operation="atualizar_certificado",
                calibracao_id=calibracao.id,
                certificado_id=certificado.id,
                request_id=getattr(request, "request_id", None),
            )

        return response.Response(
            certificado_data,
            status=status.HTTP_200_OK,
        )

    def perform_create(self, serializer):
        instance = serializer.save()
        is_checagem = self.request.query_params.get("checagem") in ["1", "true", "True"]
        if is_checagem:
            instance.instrumento.data_ultima_checagem = instance.data or None
        else:
            instance.instrumento.data_ultima_calibracao = instance.data or None


class SetorViewSet(viewsets.ModelViewSet):
    queryset = Setor.objects.all()
    serializer_class = SetorSerializer
    pagination_class = CustomPagination
    cliente_field = "cliente"
    permission_classes = [NivelPermission]

    def get_queryset(self):
        if self.action in ['retrieve', 'update', 'partial_update', 'destroy']:
            return Setor.objects.all()
        cliente_id = self.request.query_params.get("cliente_id")
        if (
            not self.request.user.is_staff
            and not self.request.user.clientes.filter(pk=cliente_id).exists()
        ):
            return Setor.objects.none()
        return Setor.objects.filter(cliente=cliente_id)

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        action_type = request.data.get('action', 'transfer_existing')
        instruments_to_move = request.data.get('instrumentsToMove') or request.data.get('instruments_to_move', [])
        instruments_to_delete = request.data.get('instrumentsToDelete') or request.data.get('instruments_to_delete', [])
        target_setor_id = request.data.get('targetSetorId') or request.data.get('target_setor_id')
        new_setor_name = request.data.get('newSetorName') or request.data.get('new_setor_name')
        
        target_setor = None
        if action_type == 'transfer_existing' and target_setor_id:
            try:
                target_setor = Setor.objects.get(id=target_setor_id)
            except Setor.DoesNotExist:
                return response.Response(
                    {"detail": "Setor de destino não encontrado."},
                    status=status.HTTP_404_NOT_FOUND
                )
            if target_setor.cliente_id != instance.cliente_id:
                return response.Response(
                    {"detail": "Setor de destino não pertence ao cliente."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        result = instance.delete(
            action=action_type,
            instruments_to_move=instruments_to_move,
            instruments_to_delete=instruments_to_delete,
            target_setor=target_setor,
            new_setor_name=new_setor_name,
        )
        
        if not result['success']:
            return response.Response(
                {"detail": result['error']},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        return response.Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=False, methods=["get"])
    def hierarquia(self, request):
        cliente_id = request.query_params.get("cliente_id")
        if not cliente_id:
            return response.Response(
                {"detail": "cliente_id é obrigatório"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if (
            not request.user.is_staff
            and not request.user.clientes.filter(pk=cliente_id).exists()
        ):
            return response.Response(
                {"detail": "Cliente não pertence ao usuário autenticado."},
                status=status.HTTP_403_FORBIDDEN,
            )

        qs = (Setor.objects
              .filter(cliente_id=cliente_id)
              .only("id", "nome", "setor_pai_id", "cliente_id")
              .order_by("nome"))
        
        nodes = {}
        roots = []
        for s in qs:
            nodes[s.id] = {
                "id": s.id,
                "nome": s.nome,
                "cliente": s.cliente_id,
                "subsetores": [],
            }

        for s in qs:
            node = nodes[s.id]
            if s.setor_pai_id:
                parent = nodes.get(s.setor_pai_id)
                if parent:
                    parent["subsetores"].append(node)
            else:
                roots.append(node)

        instrumentos_qs = (InstrumentoDoCliente.objects
                            .filter(cliente_id=cliente_id))
        
        setores_com_inst = (Setor.objects
                            .filter(cliente_id=cliente_id)
                            .prefetch_related(Prefetch("instrumentos", queryset=instrumentos_qs))
                            .only("id"))
        
        inst_by_setor = {}
        for s in setores_com_inst:
            inst_by_setor[s.id] = [
                {"id": i.id, "tag": getattr(i, "tag", None)}
                for i in s.instrumentos.all()
            ]

        for sid, payload in inst_by_setor.items():
            if sid in nodes:
                nodes[sid]["instrumentos"] = payload
        
        return response.Response(roots)


class NormativoViewSet(viewsets.ModelViewSet):
    serializer_class = NormativoSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = None

    def get_queryset(self):
        cliente_id = self.request.query_params.get('cliente')
        if cliente_id:
            return Normativo.objects.filter(cliente=cliente_id).order_by('id')
        return Normativo.objects.all().order_by('id')

    def list(self, request, *args, **kwargs):
        normativos = deduplicar_normativos(self.filter_queryset(self.get_queryset()))
        serializer = self.get_serializer(normativos, many=True)
        return response.Response(serializer.data)

    def create(self, request, *args, **kwargs):
        nome = request.data.get("nome")
        cliente_id = request.data.get("cliente") or request.query_params.get("cliente")
        if not cliente_id:
            return response.Response(
                {"cliente": "Cliente é obrigatório."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        cliente = Cliente.objects.filter(id=cliente_id).first()
        if not cliente:
            return response.Response(
                {"cliente": "Cliente não encontrado."},
                status=status.HTTP_404_NOT_FOUND,
            )

        normativo = get_or_create_normativo_cliente(nome, cliente)
        if not normativo:
            return response.Response(
                {"nome": "Nome do normativo é obrigatório."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = self.get_serializer(normativo)
        return response.Response(serializer.data, status=status.HTTP_200_OK)


class TipoInstrumentoViewSet(viewsets.ReadOnlyModelViewSet):
    """ViewSet para listar tipos de instrumentos para filtros"""
    serializer_class = TipoInstrumentoSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = None
    filter_backends = [filters.SearchFilter]
    search_fields = ['descricao', 'modelo', 'fabricante']

    def get_queryset(self):
        """
        Returns TipoInstrumento objects that are used by the client's instruments.
        For staff users, can filter by client_id parameter.
        """
        queryset = TipoInstrumento.objects.all()
        
        if self.request.user.is_staff:
            cliente_id = self.request.query_params.get('cliente_id')
            if cliente_id:
                queryset = queryset.filter(
                    intrumento__instrumentos__cliente_id=cliente_id
                ).distinct()
        else:
            cliente = self.request.user.clientes.first()
            if cliente:
                queryset = queryset.filter(
                    intrumento__instrumentos__cliente=cliente
                ).distinct()
            else:
                queryset = queryset.none()
        
        return queryset.order_by('descricao')
