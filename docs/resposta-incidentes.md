# Plano de resposta a incidentes e alertas

**Aplicação:** Fast Mail ERP e ambientes que tratem dados pessoais. Designar antes de produção um responsável pelo incidente, substituto, encarregado/DPO, contato de infraestrutura e canal de comunicação aprovado. Os nomes, telefones e escalonamentos devem ficar no runbook operacional restrito, não neste repositório.

## Alertas implementados

Configure `ALERT_WEBHOOK_URL` com endpoint HTTPS controlado e protegido como segredo. O emissor recusa HTTP e redirecionamentos, usa timeout de 3 segundos e envia somente JSON com:

- `event`: código fechado (`database_unavailable`, `backup_failure`, `http_401_burst`, `http_403_burst` ou `http_429_burst`);
- `occurred_at` e `service`;
- métricas agregadas permitidas: contagem e janela, ou ação categórica `backup`/`restore`.

Não são enviados rota, IP, usuário, corpo, query string, exceção, credencial, URL do webhook, código de entrega ou arquivo. Sem URL configurada, um aviso estruturado equivalente é enviado ao logger; a sanitização de logs continua ativa. Se o webhook falhar, o processo registra apenas falha genérica e código do evento. Alertas não devem bloquear requisições nem substituir monitoramento e revisão humana.

Padrões: limiar de 5 respostas de um mesmo status `401`, `403` ou `429` em 60 segundos, com cooldown de 300 segundos por código de status; falha do `/healthz` gera alerta de banco com cooldown; `scripts/backup_restore.py` emite `backup_failure` quando uma operação prevista falha. Ajuste por `ALERT_THRESHOLD`, `ALERT_WINDOW_SECONDS` e `ALERT_COOLDOWN_SECONDS`. Contadores são em memória por processo: em múltiplos workers, agregue por logs/monitoramento central e configure o rate limit com storage compartilhado. O envio HTTP é síncrono e limitado por timeout; webhook indisponível não tem fila/retry durável.

Os alertas do CLI de backup cobrem erros validados como `BackupError`. O scheduler deve observar também o código de saída e alertar falhas de processo, falta de execução e ausência de artefato. Nunca colocar conteúdo pessoal em argumentos, mensagens de alerta ou rótulos do scheduler.

## Procedimento

### 1. Detectar e classificar

1. Registrar hora, código do evento, serviço/ambiente e quem recebeu o alerta. Não copiar o payload HTTP da requisição nem anexar arquivo pessoal ao ticket.
2. Confirmar saúde do serviço por `/healthz`, métricas agregadas e logs sanitizados. Distinguir indisponibilidade, tentativa suspeita, limitação de tráfego, falha de backup e exposição confirmada.
3. Classificar severidade, impacto potencial, sistemas/dados envolvidos, janela temporal e se há risco atual para titulares. Acionar responsável pelo incidente e encarregado conforme procedimento interno.
4. Se houver suspeita de incidente com dados pessoais, preservar evidências com acesso restrito, cadeia de custódia e minimização. Não limpar logs, backups ou arquivos antes da avaliação de legal hold.

### 2. Conter

- **Acesso indevido/credencial comprometida:** desativar a conta ou integração afetada, invalidar sessões, revogar tokens e restringir origem/rede. Não bloquear indiscriminadamente contas legítimas só por alerta agregado.
- **Chave de digitalização exposta:** substituir `DIGITALIZACAO_API_KEY` no cofre e coordenar atualização com cada remetente; observar 401/429 sem registrar o valor recebido.
- **Segredo da aplicação exposto:** gerar `SECRET_KEY` forte e exclusiva, atualizar o secret manager, reiniciar workers e considerar sessões antigas inválidas; verificar outros serviços onde tenha sido reutilizada.
- **Credencial PostgreSQL exposta:** rotacionar credencial no provedor, limitar privilégios/rede, atualizar o secret manager e reiniciar a aplicação. Não enviar URL completa em tickets.
- **Chave de backup exposta:** gerar chave Fernet nova, proteger a antiga enquanto backups que dela dependem ainda precisarem ser restaurados; migrar ou expirar artefatos conforme decisão formal e testar restauração. Não apagar a única chave que recupera um backup válido.
- **Banco/serviço indisponível:** limitar tráfego mutável, verificar provedor/conectividade sem incluir DSN/SQL em canais públicos e restaurar somente em ambiente isolado aprovado.
- **Exposição ou alteração de dados confirmada:** preservar a evidência necessária, restringir exportações/acessos, interromper integração afetada e evitar cópias adicionais dos dados.

### 3. Erradicar e recuperar

1. Identificar causa raiz, corrigir configuração/código/conta comprometida e validar com testes, revisão e credenciais rotacionadas.
2. Restaurar backup cifrado em destino novo e isolado; verificar integridade e malware dos arquivos, versão do schema Alembic, consistência funcional e escopo de acesso.
3. Comparar idade do backup com RPO e duração observada com RTO aprovados para o serviço. Não declarar conformidade sem medições registradas.
4. Liberar o tráfego gradualmente, monitorar saúde, erros agregados e confirmações da integração. Preservar cópias de evidência sob controle e respeitar legal hold.

### 4. Comunicação e encerramento

- O responsável pelo incidente coordena fatos confirmados e aprova mensagens. Informar direção, operação, provedor e partes afetadas pelos canais contratuais apropriados.
- O encarregado/jurídico avalia notificações a titulares e autoridades, conteúdo, destinatários e prazos legais vigentes. Não presumir prazo ou obrigação antes da avaliação jurídica.
- Documentar cronologia, impacto, decisão, dados/categorias envolvidos, contenção, rotações feitas sem valores, recuperação, evidências e ações preventivas.
- Fazer retrospectiva sem culpabilização; atualizar inventário, risco, retenção, controles, testes e runbook. Exercitar o plano periodicamente e após mudanças relevantes de provedor/credenciais.

## Prontidão antes de produção

- Designar contatos e suplentes com cobertura fora do horário comercial.
- Configurar webhook HTTPS de teste, proteger a URL como segredo e validar alertas sem payload pessoal.
- Conectar logs/healthcheck ao monitoramento central, restringir acesso e definir retenção desses metadados.
- Provisionar storage de backup cifrado com lifecycle, segregação de chaves, teste de restauração e RPO/RTO aprovados.
- Simular indisponibilidade de banco, rajada de 401/403/429, falha do backup, vazamento de credencial e solicitação de titular.
- Confirmar protocolo de legal hold, comunicação, critérios de severidade e autorização para retorno do serviço.
