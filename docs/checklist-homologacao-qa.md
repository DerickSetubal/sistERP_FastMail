# Checklist de QA pré-release em homologação

Execute este roteiro em ambiente isolado, próximo da configuração de produção
(proxy, TLS, WSGI, PostgreSQL, armazenamento e limites equivalentes). Use dados
sintéticos; não copie cadastros, arquivos ou identificadores de produção.
Registre release/commit, operador, horário UTC, resultados e referência dos
laudos em local interno aprovado. Nunca registre senhas, tokens, cookies,
chaves ou URLs com credenciais.

## 1. Preparar e validar o ambiente

- [ ] Confirmar release/commit, migrações aplicadas, versão/configuração do
  PostgreSQL, backup recente e restauração de homologação disponível.
- [ ] Confirmar que os segredos foram injetados pelo cofre, distintos entre
  ambientes, e que logs e relatórios não contêm valores secretos.
- [ ] Verificar DNS/TLS, redirecionamento HTTP para HTTPS, proxy confiável,
  limite de upload e isolamento de rede conforme [deploy-producao.md](./deploy-producao.md).
- [ ] Criar dados sintéticos suficientes para os fluxos Alfa/Beta, consulta,
  listagem, exportação e, se aplicável, digitalização. Marcar os registros e
  arquivos para limpeza aprovada após o teste.

## 2. Verificação externa HTTP/HTTPS

Execute a partir de uma máquina que alcance a URL pública de homologação. O
modo de produção exige HTTPS; o JSON contém somente status e nomes de controles:

```powershell
python scripts\verify_deployment.py `
  --base-url https://qa.fastmail.intra `
  --require-https `
  --json-report C:\secure-evidence\qa-deployment.json
if ($LASTEXITCODE -ne 0) { throw "Deployment verification failed" }
```

- [ ] O comando termina com código zero e o laudo apresenta `overall: PASS`.
- [ ] `/healthz` responde 200 sem detalhes internos; `/console` responde 404.
- [ ] As chamadas sintéticas à API de digitalização rejeitam credencial ausente,
  incorreta ou padrão estritamente com 401; o POST de login sem CSRF é rejeitado.
- [ ] CSP, `nosniff`, `Referrer-Policy`, flags do cookie de sessão e HSTS estão
  presentes conforme o esquema HTTPS.
- [ ] Revisar o laudo antes de arquivá-lo e confirmar que não contém dados
  pessoais, corpos, cookies, tokens, chaves ou credenciais.

Para teste local sem TLS, use explicitamente
`--base-url http://127.0.0.1:8000` e omita `--require-https`. Esse resultado não
substitui a verificação HTTPS de homologação.

## 3. SLOs e carga controlada

Leia [performance-slos.md](./performance-slos.md) antes de executar. Use somente
o host aprovado, rotas e dados sintéticos, limites baixos e uma janela
autorizada. Não execute benchmark de carga em produção. Para um smoke test
autenticado de consulta/listagem/exportação, injete sessão e CSRF pelo cofre do
ambiente e execute, por exemplo:

```powershell
$env:LOAD_CHECK_ALLOWED_HOSTS = "qa.fastmail.intra"
# Injetar LOAD_CHECK_HEADERS_JSON, LOAD_CHECK_CSRF_TOKEN e
# LOAD_CHECK_QUERY_BARCODE pelo secret manager; não inserir valores no histórico.
python scripts\load_check.py `
  --base-url https://qa.fastmail.intra `
  --route consulta=POST:/consulta/entregas `
  --route listing=GET:/operacao/listas `
  --route export=GET:/relatorios/entregadores/pendencias?export=csv `
  --requests 60 --duration-seconds 30 --concurrency 4 --rate-limit 2
if ($LASTEXITCODE -ne 0) { throw "Load check failed" }
```

- [ ] Confirmar que a execução respeitou os tetos internos e não gerou
  alterações fora dos dados de teste.
- [ ] Comparar p95/p99 e erros por rota com as metas propostas em
  [performance-slos.md](./performance-slos.md). As metas são referências até
  aprovação formal; poucas amostras não comprovam p99 nem disponibilidade mensal.
- [ ] Registrar quantidade de amostras, concorrência, taxa, duração, tamanho do
  conjunto, percentis, status, erros e condições de infraestrutura. Não marque
  SLO como aprovado com base apenas em teste local ou amostra insuficiente.

A API de digitalização grava dados. Só a inclua com `--allow-mutations`, chave
de homologação e banco/armazenamento descartáveis, observando o limite de
requisições documentado no próprio script.

## 4. Drill RPO/RTO PostgreSQL

Provisionar uma base vazia e isolada, diferente da origem, e injetar
`DATABASE_URL`, `DRILL_RESTORE_DATABASE_URL` e `BACKUP_ENCRYPTION_KEY` pelo
secret manager. Seguir o comando e a preparação detalhados em
[evidencias-rpo-rto.md](./evidencias-rpo-rto.md):

```powershell
python scripts\drill_restore.py `
  --uploads-dir C:\app\instance\uploads `
  --temp-parent C:\secure-temp `
  --json-report C:\secure-evidence\fastmail-rpo-rto.json `
  --max-rpo-seconds 86400 `
  --max-rto-seconds 14400
if ($LASTEXITCODE -ne 0) { throw "PostgreSQL restore drill failed" }
```

- [ ] Confirmar que engine é PostgreSQL, o destino é isolado e vazio, e a
  origem não foi alterada.
- [ ] Exigir veredito `PASS`, integridade verificada e revisão Alembic
  consistente; qualquer falha ou limite excedido bloqueia o release até
  investigação e novo drill aprovado.
- [ ] Arquivar JSON e preencher a tabela operacional em
  [evidencias-rpo-rto.md](./evidencias-rpo-rto.md). O RPO/RTO medido não inclui
  todos os tempos de provisionamento e retomada do serviço.

## 5. Regressão manual dos fluxos Alfa/Beta

Usar contas de teste com perfis reais de autorização (admin com MFA, operador e
consulta), sem compartilhar credenciais entre pessoas. Não desabilitar MFA nem
elevar permissões para facilitar a execução.

| Perfil / fluxo | Verificações |
|---|---|
| Admin com MFA | Autenticar com MFA; confirmar acesso administrativo autorizado, configuração/consulta de registros sintéticos e trilha de auditoria. Confirmar que ações administrativas não ficam disponíveis sem o segundo fator. |
| Operador — Alfa | Percorrer o fluxo Alfa de ponta a ponta com registros sintéticos: localizar, atualizar/operar e confirmar estados, permissões e mensagens esperadas; verificar que não consegue executar ações administrativas fora do perfil. |
| Operador — Beta | Percorrer o fluxo Beta de ponta a ponta; validar transições, duplicidade/idempotência onde aplicável, erros recuperáveis e auditoria. |
| Consulta | Consultar registros sintéticos permitidos; confirmar escopo somente leitura, ausência de ações de alteração e comportamento correto para itens fora do escopo. |
| Sessão e segurança | Validar expiração/logout, acesso direto a rotas protegidas, CSRF nas operações de navegador e ausência de dados sensíveis em mensagens/logs visíveis ao usuário. |

- [ ] Registrar resultado, perfil, caso/registro sintético e evidência não
  sensível de cada fluxo. Não anexar screenshots com dados reais, cookies ou
  códigos de MFA.
- [ ] Confirmar que defeitos bloqueadores foram corrigidos e reexecutados; abrir
  itens para desvios não bloqueadores com responsável e prazo.
- [ ] Limpar os dados e arquivos sintéticos conforme o procedimento aprovado,
  revogar credenciais temporárias e confirmar que não restaram tokens em logs.

## Decisão de release

- [ ] Verificação externa HTTPS: **PASS**
- [ ] SLOs homologados e evidências registradas: **PASS / aprovado**
- [ ] Drill PostgreSQL RPO/RTO: **PASS**
- [ ] Fluxos Alfa/Beta e perfis: **PASS**
- [ ] Riscos remanescentes aceitos formalmente por responsáveis de produto,
  operações e segurança.

Qualquer falha de integridade, segurança, autorização, backup/restauração ou
limite de RPO/RTO bloqueia a aprovação até haver investigação, mitigação e
reexecução documentada.
