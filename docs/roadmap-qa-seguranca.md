# Roadmap de QA e segurança — Fast Mail ERP

**Objetivo:** transformar os achados de QA em trabalho priorizado e critérios verificáveis para um piloto seguro e, depois, produção com dados pessoais.  
**Base:** `qa-resultados.json`, `qa-sistema-alfa-beta.html`, `analise-legado-fastmail.html` e `comparativo-logist-vs-web.html` fornecidos; QA executado em 01/12/2026. A inspeção do código disponível neste workspace foi feita em 02/12/2026.  
**Importante:** o relatório é uma fotografia daquela execução, não uma certificação do estado atual. Reexecutar a suíte após cada correção.

## Resumo executivo

O QA registrou **80% geral / GO com ressalvas**, com o núcleo do sistema e o fluxo alfa em 100%, desempenho em 100%, beta em 87%, conformidade em 78% e **segurança em 25% / NO-GO**. A recomendação é manter apenas piloto interno controlado até fechar os bloqueadores. O score geral não compensa uma falha crítica de segurança.

Há um bom núcleo operacional — cadastro, coleta, listas, liberação, baixa, consulta e relatórios — e regras de negócio importantes já cobertas por testes. O trabalho prioritário não é ampliar telas: é impedir acesso indevido e exposição de dados, configurar a aplicação para produção e comprovar isso com testes negativos.

## O que já foi feito / evidenciado

| Área | Evidência nos anexos | Leitura |
|---|---|---|
| Fluxo operacional | Sistema 12/12 e Alfa 18/18; cadastro → coleta → lista → liberação → baixa, incluindo duplicata/recoleta e datas inválidas bloqueadas | Núcleo operacional demonstrado no ambiente e nos dados de teste |
| Funcionalidades principais | Telas de consulta, SAC, operação, relatórios e segurança responderam nos testes de sistema | Smoke tests positivos; não substituem teste de autorização |
| Auditoria | Tela e registros de auditoria acessíveis; timeline da entrega consultável | Base útil para rastreabilidade; falta validar conteúdo, proteção e retenção |
| Autenticação básica | Login e páginas protegidas redirecionam usuário anônimo; troca de senha disponível | Autenticação existe, mas há gaps de sessão, senha, CSRF e controle por perfil |
| Desempenho local | p95 abaixo de 15 ms nos endpoints amostrados; 20 requisições concorrentes concluíram | Resultado promissor apenas para localhost e baixa carga; não representa produção |
| Arquitetura | Análise descreve app factory Flask, blueprints, serviços e testes automatizados | Boa base para endurecimento sem reescrever o produto |
| Configuração após correções P0 | Configuração de produção exige segredos fortes; login restringe `next` a caminhos locais; backup requer papel de administrador; entrada WSGI via `wsgi.py`/Waitress | Correções cobertas pela suíte e smoke test; segredos locais ignorados pelo Git e boot piloto validado com banco isolado |

## Roadmap priorizado

Estimativas são indicativas, para uma pessoa familiarizada com o código; não incluem revisão jurídica, provisionamento de infraestrutura ou dependências externas.

### P0 — Conter exposição e fechar os bloqueadores (1–3 dias)

**Status em 02/12/2026:** as correções P0 foram implementadas e cobertas pela suíte (`python -m pytest -q`: 26 testes e 14 subtests aprovados). O smoke test HTTP real via Waitress passou com `DEBUG=false`: `/console` respondeu 404, a API de digitalização sem chave/chave antiga respondeu 401, POST sem CSRF respondeu 400 e as rotas de gestão de usuários e backup negaram acesso ao operador com 403. Para o piloto local, `scripts/rotate_secrets.py` gerou os segredos, que foram gravados apenas no `.env` ignorado pelo Git, com ACL restrita ao usuário local, e carregados no processo antes do boot WSGI. O banco piloto isolado `instance/fastmail-pilot.db` foi inicializado; o banco local preexistente foi preservado. O login administrativo com `INITIAL_ADMIN_PASSWORD` funcionou, a credencial legada conhecida foi rejeitada e `/console` retornou 404. O processo Waitress de teste foi encerrado. Não exponha o servidor WSGI diretamente à internet.

- [x] Fazer `DEBUG` vir exclusivamente do ambiente, falso por padrão e proibido fora de desenvolvimento; testar que `/console` não está disponível. Criar entrypoint WSGI explícito e documentar inicialização via Waitress/Gunicorn.
- [x] Remover chaves e segredos padrão. Exigir `SECRET_KEY` e chave de digitalização; rejeitar valores fracos conhecidos em produção.
- [x] Rotacionar os segredos para o piloto local em `.env`, explicitamente ignorado pelo Git e com ACL restrita; carregar as variáveis no processo WSGI. Nunca incluir nem exibir os valores em commits/logs.
- [x] Executar smoke test HTTP via WSGI/Waitress com segredos fortes temporários e `DEBUG=false`; confirmar `/console` 404, API sem chave/chave antiga 401, POST sem CSRF 400 e rotas protegidas sem papel de admin 403.
- [x] Corrigir o `next` do login: aceitar apenas caminhos locais; rejeitar URL absoluta, esquema/protocolo-relative e entradas malformadas.
- [x] Aplicar autorização por papel no servidor para cadastro, operação, consulta, relatórios, SAC e gestão de usuários; bloquear troca de escopo fora do distribuidor atribuído.
- [x] Restringir backup completo a administradores; registrar sucesso e negação com usuário, data/hora e resultado, sem incluir os dados exportados no log.
- [x] Exigir a chave da API de digitalização antes de processar o payload; chave ausente, incorreta ou não configurada resulta em 401.
- [x] Proteger formulários, logout, exportação e chamadas AJAX com CSRF; exigir token no servidor.
- [x] Remover senhas fixas do seed; exigir senha inicial por ambiente e rejeitar senha seed ausente/fraca ao inicializar banco vazio.
- [x] Bloquear credenciais legadas conhecidas: exigir rotação administrativa antes do boot e desativar contas seed não-administrativas ainda usando a senha padrão antiga.

**Critérios de saída P0**

- [x] Nenhum dos três achados críticos pode ser reproduzido: debugger/console inacessível, credencial padrão não autentica e modo debug desligado.
- [x] Redirecionamento externo é rejeitado; POST sem CSRF é rejeitado.
- [x] Testes de autorização negativos comprovam `403` para as ações proibidas cobertas pela suíte, para usuário autenticado sem papel, inclusive por chamada HTTP direta.
- [x] Usuário não-administrador não baixa backup; chave antiga/ausente da API não autoriza. Achados P0 críticos/altos corrigidos e suíte aprovada.
- [x] Segredos novos e próprios instalados no ambiente piloto local; validar o boot WSGI usando a configuração carregada de `.env`.

### P1 — Sessões, autenticação e hardening HTTP (3–5 dias)

**Status:** política de senha, sessões, rate limit, cookies/proxy, headers HTTP, validação de uploads e MFA TOTP obrigatório para administradores implementados e cobertos por testes. O MFA usa segredo cifrado, QR local, confirmação CSRF, códigos de recuperação de uso único e segundo fator no login; não se adotará expiração periódica arbitrária de senha.

- [x] Definir política de senha: 14–128 caracteres, pelo menos oito caracteres distintos, bloqueio local de senhas comuns/conhecidas e feedback sem ecoar a senha; aceitar frases-senha sem exigir classes arbitrárias.
- [x] Exigir MFA TOTP de administradores antes do acesso às demais rotas; cifrar o segredo em repouso, armazenar hashes dos códigos de recuperação e exigir segundo fator no login. Administradores podem reiniciar o MFA de outra conta, com invalidação de sessões e auditoria sem segredos.
- [x] Limitar login (10 POSTs/15 min) e API de digitalização (120 POSTs/min) por IP, com resposta 429/`Retry-After`; não bloquear contas. Para múltiplos workers, configurar armazenamento compartilhado em `RATELIMIT_STORAGE_URI`.
- [x] Aplicar expiração de sessão após 30 minutos de inatividade e limite absoluto de 12 horas; invalidar sessões ao sair, trocar senha, desativar conta ou alterar privilégios/escopo do usuário.
- [x] Configurar cookies `Secure` automaticamente em produção (com override explícito para HTTP local), além de `HttpOnly`/`SameSite=Lax`; habilitar `ProxyFix` somente com `TRUSTED_PROXY_COUNT` positivo e proxy confiável configurado para sobrescrever os cabeçalhos encaminhados.
- [x] Implementar CSP com `frame-ancestors 'none'`, `base-uri 'self'`, `X-Content-Type-Options` e `Referrer-Policy`; documentar a exceção `'unsafe-inline'` exigida pelos templates. HSTS é opt-in e só enviado em requisições HTTPS.
- [x] Limitar upload a 10 MiB por arquivo e 15 MiB por requisição; validar extensão e assinatura PNG/JPEG/GIF/WEBP/PDF, rejeitar nomes com path traversal, gerar nomes internos UUID e garantir contenção canônica no diretório de uploads para gravação/leitura/exclusão.

**Critérios de saída P1**

- [x] Testes automatizados verificam flags `HttpOnly`, `SameSite` e `Secure` via HTTPS confiável, headers esperados e ausência de HSTS por padrão.
- [x] Testes automatizados verificam timeout/invalidação de sessão e limites de login/API.
- [x] Testes automatizados verificam enrollment obrigatório e protegido por CSRF, confirmação TOTP, códigos de recuperação de uso único, segundo fator, rate limit por IP, invalidação de sessões no reset e ausência de segredos em logs/auditoria.
- [x] Upload excedente, tipo não permitido, assinatura incompatível e tentativa de path traversal são rejeitados sem gravar arquivo fora da área de armazenamento.
- [x] CSP mantém os assets locais e documenta a exceção inline necessária; HSTS fica desabilitado por padrão.

### P2 — Proteger dados e preparar operação de produção (1–2 semanas)

**Status parcial:** os artefatos técnicos e testes estão disponíveis: inventário/matriz de acesso, política e CLI de expurgo, alertas/runbook, suporte PostgreSQL/Alembic, backup cifrado, drill, `/healthz`, template de ambiente e configuração de deploy, preflight e verificação externa HTTPS. O checklist de deploy e o pacote formal de liberação consolidam a execução e aprovação. Nenhum artefato local comprova provisionamento, criptografia efetiva, agendamento/monitoramento, drill PostgreSQL real, revisão independente ou aprovação humana.

- [x] Inventariar dados pessoais tratados, tabelas/campos, finalidades, bases legais sugeridas, retenção, integrações e matriz de acesso; aprovação por controlador/jurídico e responsáveis continua pendente (`docs/lgpd-inventario-acesso.md`).
- [x] Aplicar escopo de distribuidor/cliente em consultas, relatórios, SAC e exportações; minimizar campos pessoais de perfis não administrativos e enviar buscas com dados pessoais por POST em vez de URLs.
- [x] Sanitizar logs e auditoria, pseudonimizar o usuário nos eventos, evitar payloads nos registros e retornar erros genéricos sem stack traces ou consultas SQL.
- [x] Publicar aviso acessível em `/privacidade`, adicionar links no login/rodapé e configurar o canal por `PRIVACY_CONTACT_EMAIL`. Revisão legal e definição de retenção ainda pendentes.
- [x] Documentar prazos propostos e descarte para registros operacionais, auditoria, arquivos e backups; CLI `scripts/retention_purge.py` usa dry-run por padrão e exige `--execute`. Aprovação legal/contratual e operação periódica ainda pendentes (`docs/retencao-descarte.md`).
- [x] Fornecer configuração/documentação reproduzível para PostgreSQL com TLS, proxy HTTPS/HSTS, volumes protegidos e chaves segregadas (`.env.production.example`, `deploy/`, `docs/deploy-producao.md`).
- [ ] Provisionar e comprovar em infraestrutura real TLS validado e criptografia em repouso para banco, arquivos e backups; aprovar acesso, segregação e rotação de chaves.
- [x] Disponibilizar CLI de backup cifrado com chave dedicada, snapshot do banco/arquivos autorizados, validação de caminhos e restauração em alvo isolado; registrar idade do backup e duração sem payload pessoal.
- [x] Criar drill automatizado de backup cifrado/restauração SQLite e PostgreSQL isolada, com integridade, revisão Alembic e evidência JSON RPO/RTO sanitizada (`scripts/drill_restore.py`, `docs/evidencias-rpo-rto.md`); testes locais/mocks aprovados, sem drill contra PostgreSQL real.
- [x] Disponibilizar configuração/rotina de backup cifrado e retenção no artefato de deploy (`deploy/docker-compose.prod.yml`).
- [ ] Ativar e monitorar backup em ambiente real; demonstrar restauração PostgreSQL provisionada e aprovar metas RPO/RTO com evidência operacional. Exportação manual não substitui backup protegido.
- [x] Configurar suporte a PostgreSQL e migrations Alembic versionadas, com upgrade explícito antes do deploy e sem `create_all()`/ALTER improvisado no boot.
- [x] Criar template `.env.production.example`, artefatos em `deploy/`, preflight (`scripts/preflight_prod.py`) e checklist reproduzível de deploy/migrations/TLS/WSGI/alertas (`docs/deploy-producao.md`).
- [ ] Provisionar PostgreSQL gerenciado/operado com controle de acesso e rede.
- [ ] Rodar Flask por servidor WSGI apropriado atrás de proxy HTTPS; separar configuração, segredos e banco por ambiente; restringir rede e privilégios do processo.
- [x] Adicionar `/healthz` com verificação de conectividade ao banco e resposta/log genéricos sem payloads pessoais nem segredos.
- [x] Emitir alertas agregados para falha do banco, rajadas de 401/403/429 e falha do CLI de backup; documentar resposta, contenção, rotação e recuperação sem payloads pessoais (`docs/resposta-incidentes.md`).
- [ ] Configurar/testar webhook, monitoramento central, contatos e exercícios operacionais no ambiente real.
- [x] Documentar os gates de infraestrutura, privacidade, QA, revisão independente e Go-Live em `docs/pacote-liberacao-producao.md`; preencher e assinar somente após anexar evidências reais.

**Critérios de saída P2**

- [x] Artefatos de deploy, preflight, drill, verificação externa e dossiê de liberação disponíveis e cobertos pela suíte.
- [ ] HTTPS obrigatório, PostgreSQL/rede e criptografia em repouso configurados e evidenciados no ambiente real; banco/arquivos sem exposição pública.
- [ ] Restauração PostgreSQL demonstrada e dentro dos RPO/RTO formalmente aprovados.
- [ ] Matriz de acesso, inventário, bases legais, aviso de privacidade e retenção aprovados pelos responsáveis.
- [ ] Revisão independente sem achados críticos/altos abertos; plano datado e aceito para eventuais médios/baixos.

### P3 — Regressão contínua e escopo funcional (contínuo)

- [x] Automatizar a regressão RBAC de cada rota/método protegido e os casos conhecidos de API de digitalização, console/debugger, logs, CSRF, cookies e headers; CI roda em push/PR com migrations, suíte completa e verificação de segredos/arquivos de ambiente. `qa-resultados.json` não estava disponível no workspace, então esta cobertura se baseia nos achados já registrados neste roadmap e nos testes existentes.
- [x] Corrigir as asserções regressivas documentadas para a API exigir 401 antes de validar payload, console/debugger indisponível em configuração de produção e ausência de segredos/PIN nos logs; validar tokens CSRF e flags de segurança.
- [ ] Reexecutar QA de sistema, alfa, beta, segurança, conformidade e desempenho em ambiente próximo de produção, com dados sintéticos e perfis reais de privilégio.
- [x] Criar verificador pós-deploy HTTP/HTTPS, relatório JSON sanitizado e testes WSGI para controles presentes/ausentes (`scripts/verify_deployment.py`, `tests/test_verify_deployment.py`).
- [x] Documentar roteiro integrado de reexecução de QA, SLOs, drill e fluxos Alfa/Beta (`docs/checklist-homologacao-qa.md`).
- [x] Adicionar benchmark sintético parametrizável (`scripts/load_check.py`) com percentis, taxa/status de erros e cenários de consulta, listagem/exportação e digitalização; execução limitada a loopback/host allowlist e limites conservadores. Testes automatizados exercitam requisições reduzidas, métricas e proteções.
- [x] Documentar publicação/interpretação de resultados e SLOs iniciais de referência (`docs/performance-slos.md`); metas ainda não validadas em ambiente próximo de produção.
- [ ] Executar benchmark autorizado próximo de produção com hardware, conjunto sintético representativo, concorrência/duração acordadas e monitoramento; aprovar ou revisar os SLOs com operação.
- [x] Inventariar filtros e comportamento atuais da consulta, registrar o que não pode ser confirmado sem o comparativo e propor prioridade de importação por layout/tipos de lista (`docs/escopo-funcional-p3.md`).
- [ ] Confirmar com a operação quais diferenças de filtro/layout são regressões e quais tipos de lista são necessários; o arquivo comparativo citado no roadmap não está disponível neste workspace.
- [x] Publicar matriz proposta para módulos atuais, Financeiro, WMS, Telemarketing e paridade não justificada (`docs/escopo-funcional-p3.md`); propostas não equivalem a aprovação de produto.
- [ ] Aprovar com produto/negócio quais módulos entram em release futura e quais ficam fora do escopo. Não misturar paridade funcional com gate de segurança.
- [x] Consolidar os gates de produção e quadros de evidência/aprovação em `docs/pacote-liberacao-producao.md`; decisão e assinaturas continuam pendentes.

**Critérios contínuos:** CI verde; nenhum segredo em repositório/log; testes negativos de autorização obrigatórios; reteste dos achados antes de release; aprovação de produto e segurança documentada.

## Ajustes recomendados no próprio QA

Os resultados incluem alguns casos que não demonstram aquilo que o nome sugere. Corrigir o teste antes de usar score como gate:

1. **API sem autenticação:** resposta `400` por parâmetro ausente não prova autenticação. Enviar payload inválido e válido sem credencial e exigir `401`; depois testar credencial errada, chave padrão e credencial válida em cenários separados.
2. **Console e debug:** testar processo de produção, sem debugger, e confirmar que `/console` não existe/não revela console. Não depender somente de resposta HTTP 200 para inferir exposição.
3. **PIN de debugger:** o resultado aparece como `ok: true` apesar de dizer que o PIN está nos logs. Corrigir o sentido da asserção: PIN presente deve falhar o gate.
4. **RBAC:** verificar resposta e ausência de efeitos colaterais em cada rota mutável, API, download, exportação e identificador de outro escopo; testar todos os perfis e acesso anônimo.
5. **Headers/cookies/CSRF:** validar em ambiente HTTPS de produção, inspecionando flags e tokens em formulários e requisições reais; expectativas de HSTS/Secure em localhost devem ser tratadas separadamente.
6. **Performance:** publicar tamanho/conjunto dos dados, hardware, versão, concorrência, duração e percentis. `n=10` em localhost serve como smoke test, não como evidência de capacidade de produção.

## Gate de liberação

- **Piloto interno:** **GO (liberado para piloto interno controlado)** no ambiente local validado, com segredos próprios fora do Git e banco piloto isolado. Preferir dados sintéticos; limitar rede e usuários, manter plano de reversão e não expor diretamente o servidor WSGI à internet.
- **Beta externo:** **CONDICIONAL** — o MFA administrativo está implementado e coberto por testes. A liberação depende somente da operação ponta a ponta em HTTPS e da revisão/aprovação da matriz de papéis.
- **Produção com dados sensíveis:** **NO-GO** até aprovação dos gates do [pacote de liberação](./pacote-liberacao-producao.md), incluindo evidência de infraestrutura real, drill PostgreSQL, revisão independente, processo de incidentes e aprovações de privacidade/operação.

**Decisão atualizada em 04/12/2026:** P0 passou na suíte e no smoke test local via Waitress; MFA TOTP obrigatório para administradores foi implementado. Artefatos de deploy, preflight, drill PostgreSQL, verificação pós-deploy, QA e dossiê formal estão no repositório, e a suíte automatizada passou. Isso não demonstra execução contra infraestrutura real nem aprovação dos responsáveis. O beta externo permanece **CONDICIONAL** à operação ponta a ponta em HTTPS e à revisão/aprovação da matriz de papéis. Produção com dados sensíveis permanece **NO-GO** até concluir e assinar os gates do dossiê.
