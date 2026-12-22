# Backend - B&F Laboratório de Metrologia

Este diretório contém o código-fonte do backend para o site de gestão de instrumentos pela empresa B&F Laboratório de Metrologia.

## Descrição

O backend foi construído usando Django Rest Framework e oferece uma API para suportar as funcionalidades do frontend. Além disso, foi integrado o serviço de envio de e-mails utilizando o SendGrid.

## Armazenamento temporário das exportações de instrumentos

Em desenvolvimento, configure `PRIVATE_EXPORT_STORAGE=filesystem` e
`PRIVATE_EXPORT_LOCAL_PATH=/tmp/instrument-exports`. O Docker Compose monta um
volume nomeado nesse caminho somente nos serviços `web` e `celery_worker`, para
que o worker gere o CSV e o endpoint autenticado consiga baixá-lo. O volume não
é um bind mount e pode ser removido; perder esses arquivos em desenvolvimento é
esperado. Um arquivo removido é tratado como relatório expirado, sem erro 500.

Em produção, configure `PRIVATE_EXPORT_STORAGE=spaces`. As exportações usam as
credenciais e o `AWS_STORAGE_BUCKET_NAME` já existentes, sempre como objetos
privados sob `PRIVATE_EXPORT_LOCATION=exports/instrumentos`. Nenhuma URL pública
é retornada: o download passa pelo endpoint autenticado. Os arquivos expiram em
24 horas e a limpeza é agendada pelo Celery Beat.

### Funcionalidades Principais

- API para gerenciar pedidos de calibração e informações de instrumentos.
- Integração com o serviço SendGrid para envio de e-mails automatizados.

## Tecnologias Utilizadas

- Django
- Django Rest Framework

## Observabilidade HTTP

Cada resposta tem `X-Request-ID`; chamadas com origem permitida por CORS podem ler
esse header. O servidor sempre gera um ID novo e não aceita o ID enviado pelo
cliente. Erros HTTP e operações de escrita geram um evento JSON em stderr; leituras
bem-sucedidas não geram evento. `endpoint` e `operation` usam o nome da rota, sem
valores da URL. `validation_errors` contém apenas nomes de campos e códigos do DRF.
O `client_id` só é preenchido quando a view já resolveu um cliente autorizado.
Em casos ambíguos ou sem resolução, fica `null`; a claim `cliente` do JWT não é
usada para essa identificação. Falhas internas da observabilidade geram um
evento mínimo de contingência em stderr, sem alterar a resposta da API.
Os eventos HTTP são limitados a 4096 bytes. Logs de aplicação e segurança usam
um formato JSON que não inclui mensagens ou exceções brutas.

Exemplos de investigação com `jq` no host Docker (substitua o container e os IDs):

```bash
docker logs <backend-container> 2>&1 | jq -R 'fromjson? | select(.event == "http_request" and .request_id == "<request-id>")'
docker logs <backend-container> 2>&1 | jq -R 'fromjson? | select(.event == "http_request" and .client_id == 61)'
docker logs <backend-container> 2>&1 | jq -R 'fromjson? | select(.event == "http_request" and .user_id == 42)'
docker logs <backend-container> 2>&1 | jq -R 'fromjson? | select(.event == "http_request" and .endpoint == "instrumento-empresa-list" and .status == 400)'
docker logs <backend-container> 2>&1 | jq -R 'fromjson? | select(.event == "http_request" and any(.validation_errors[]; .code == "required"))'
docker logs <backend-container> --since '2026-12-09T11:58:00-03:00' --until '2026-12-09T12:13:00-03:00' 2>&1 | jq -R 'fromjson? | select(.event == "http_request")'
```

O horário `timestamp` do JSON é UTC com offset explícito. A retenção e rotação
dos logs Docker dependem da configuração da VM e serão definidas na etapa de
infraestrutura.
