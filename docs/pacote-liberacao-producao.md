# Pacote de liberação para produção — Fast Mail ERP

**Finalidade:** reunir os gates executivos para autorizar o uso do Fast Mail ERP
com dados sensíveis. Os artefatos do repositório demonstram preparo técnico,
mas não comprovam que infraestrutura real foi provisionada, testada ou aprovada.

**Decisão atual:** **NO-GO para produção com dados sensíveis** até que os gates
aplicáveis abaixo tenham evidência válida e aprovação registrada. Não substituir
evidência operacional por testes locais ou marcar aprovações em nome de seus
responsáveis.

## Bloco A — Infraestrutura, criptografia e resiliência (P2)

| Gate | Evidência / execução exigida | Critério de aceite | Estado |
|---|---|---|---|
| Deploy e pré-voo | Seguir [deploy-producao.md](./deploy-producao.md); revisar [`deploy/`](../deploy/), [`.env.production.example`](../.env.production.example) e executar [`scripts/preflight_prod.py`](../scripts/preflight_prod.py) no release e ambiente-alvo. | Configuração de produção carregada por secret manager; preflight aprovado e migrations aplicadas. Não anexar valores de segredos. | Pendente de execução no servidor |
| PostgreSQL e criptografia | Evidência do provedor/configuração para PostgreSQL privado, TLS com CA/hostname validados e criptografia em repouso de banco, volumes, arquivos e backups; registrar segregação/acesso às chaves e plano de rotação. | Sem acesso público indevido; chaves separadas dos dados e protegidas; evidência do provedor revisada por operações/segurança. | Pendente de evidência real |
| Proxy HTTPS/HSTS | Configuração ativa do proxy e certificado; validar redirecionamento HTTP→HTTPS, headers encaminhados, HSTS e ausência de acesso externo direto ao WSGI/banco. | Teste feito na URL real e origem/rede coerentes com `TRUSTED_PROXY_COUNT`. | Pendente de execução no servidor |
| Verificação externa | Executar [`scripts/verify_deployment.py`](../scripts/verify_deployment.py) contra a origem pública aprovada, com `--require-https` e `--json-report`; arquivar o laudo. | `overall: PASS`, nenhum controle ausente; laudo revisado para confirmar que não contém dados pessoais ou segredos. | Pendente de laudo real |
| Drill PostgreSQL e RPO/RTO | Seguir [evidencias-rpo-rto.md](./evidencias-rpo-rto.md); executar [`scripts/drill_restore.py`](../scripts/drill_restore.py) com `--json-report` em banco PostgreSQL descartável, isolado e distinto da origem. | Integridade/revisão Alembic verificadas; `PASS` dentro de metas RPO/RTO formalmente aprovadas; JSON sanitizado anexado e restauração revisada. | Pendente de drill real e aprovação das metas |
| Alertas e resposta | Configurar e testar `ALERT_WEBHOOK_URL`, monitoramento central, alertas de falha/ausência de backup e contatos conforme [resposta-incidentes.md](./resposta-incidentes.md). | Teste de alerta confirmado, contatos/escalonamento designados e runbook de contenção/recuperação aprovado. | Pendente de configuração e exercício real |

**Registro de evidências do Bloco A**

| Gate | Ambiente / release | Evidência anexada (URI ou referência restrita) | Resultado | Responsável | Data |
|---|---|---|---|---|---|
| Deploy / preflight / proxy / TLS | — | — | Pendente | — | — |
| PostgreSQL / criptografia | — | — | Pendente | — | — |
| Verificação externa HTTPS | — | — | Pendente | — | — |
| Drill PostgreSQL / RPO/RTO | — | — | Pendente | — | — |
| Alertas / resposta a incidente | — | — | Pendente | — | — |

## Bloco B — Privacidade, retenção e matriz de acesso (LGPD / P1–P2)

| Gate | Evidência / execução exigida | Critério de aceite | Estado |
|---|---|---|---|
| Inventário e matriz de papéis | Aprovação formal do controlador, encarregado/jurídico e negócio sobre [lgpd-inventario-acesso.md](./lgpd-inventario-acesso.md), finalidades, bases legais, papéis, escopos e integrações. | Responsáveis identificados; decisões e exceções documentadas. A matriz técnica proposta não é aprovação jurídica. | Pendente de aprovação formal |
| Aviso de privacidade | Revisar o conteúdo acessível em `/privacidade`, canal de contato e textos no login/rodapé. | Controlador/jurídico aprovam conteúdo, canal e processo para solicitações de titulares antes do uso com dados reais. | Pendente de revisão/aprovação |
| Retenção e descarte | Aprovar [retencao-descarte.md](./retencao-descarte.md), prazos e legal holds; revisar o dry-run de [`scripts/retention_purge.py`](../scripts/retention_purge.py) e registrar janela, operador e método periódico de execução. | Parâmetros aprovados, dry-run revisado, execução agendada/monitorada e descarte de backups remotos definido. Não executar purge real sem autorização. | Pendente de aprovação e agendamento |

## Bloco C — Desempenho, QA e escopo funcional (P3)

| Gate | Evidência / execução exigida | Critério de aceite | Estado |
|---|---|---|---|
| SLOs | Executar [`scripts/load_check.py`](../scripts/load_check.py) em homologação representativa, dentro de janela autorizada, e revisar [performance-slos.md](./performance-slos.md). | Amostra, ambiente, hardware, volume sintético, taxas, percentis e erros registrados; responsáveis de produto/operação aprovam ou revisam as metas. O benchmark não deve ser executado em produção. | Pendente de benchmark e aprovação |
| Reexecução de QA | Seguir [checklist-homologacao-qa.md](./checklist-homologacao-qa.md), incluindo verificação HTTPS, SLO, drill e fluxos Alfa/Beta com dados sintéticos e perfis reais. | Evidência anexada para admin com MFA, operador e consulta; defeitos bloqueadores corrigidos/retestados e resultado aprovado por QA/operação. | Pendente de execução em homologação |
| Escopo funcional futuro | Revisar [escopo-funcional-p3.md](./escopo-funcional-p3.md), filtros, layouts e módulos propostos. | Produto/operação registram formalmente itens no escopo, releases futuras e itens fora do escopo. Não ampliar escopo por inferência de paridade com legado. | Pendente de decisão formal |

## Bloco D — Revisão independente e termo de Go-Live

### Revisão de segurança independente

Registrar revisão por pessoa/equipe independente da implementação. Anexar escopo,
release/commit, ambiente, data, método e relatório integral em repositório
restrito. Este quadro contém apenas metadados e status; não copiar evidências com
dados sensíveis para este documento.

| Revisor / entidade | Escopo e release | Data da revisão | Críticos abertos | Altos abertos | Médios/baixos abertos | Plano de ação (responsável e data) | Evidência restrita | Aceite |
|---|---|---|---:|---:|---:|---|---|---|
| — | — | — | — | — | — | — | — | Pendente |

**Gate:** zero achados críticos ou altos abertos. Achados médios/baixos exigem
avaliação de risco e plano de ação com responsável e data; exceções devem ter
aceite explícito do responsável de segurança e do negócio. Achados críticos ou
altos não podem ser dispensados por este quadro.

### Termo de aprovação final

Todos os gates A–D aplicáveis devem ter resultado aprovado e evidência anexada
antes da decisão. Um status pendente, evidência ausente, `FAIL` ou exceção sem
aceite mantém o **NO-GO**. A aprovação vale somente para o release e ambiente
identificados abaixo; alterações relevantes exigem reavaliação.

| Aprovador | Área | Evidência Anexada | Status | Data |
|---|---|---|---|---|
| — | Engenharia / release | — | Pendente | — |
| — | Infraestrutura / SRE | — | Pendente | — |
| — | Segurança independente | — | Pendente | — |
| — | Controlador / Jurídico / Privacidade | — | Pendente | — |
| — | Produto / Operação / QA | — | Pendente | — |
| — | Responsável executivo pelo Go-Live | — | Pendente | — |

**Release / commit:** —

**Ambiente e data prevista:** —

**Decisão final:** **PENDENTE — NO-GO**

**Restrições, exceções aceitas e data de reavaliação:** —
