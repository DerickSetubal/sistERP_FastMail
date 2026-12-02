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
| Configuração atual inspecionada | `config.py` ainda define valores padrão para `SECRET_KEY` e `DIGITALIZACAO_API_KEY`; `auth.py` redireciona diretamente para `next`; backup exige login, mas não papel de administrador | Confirma no workspace atual riscos também apontados pelo QA. Tratar os defaults como bloqueadores, não como configuração aceitável |

## Roadmap priorizado

Estimativas são indicativas, para uma pessoa familiarizada com o código; não incluem revisão jurídica, provisionamento de infraestrutura ou dependências externas.

### P0 — Conter exposição e fechar os bloqueadores (1–3 dias)

**Status do código:** as correções P0 foram implementadas e cobertas por testes. Há um entrypoint WSGI (`wsgi.py`) e configuração de produção com Waitress; antes de usar dados reais, ainda é necessário configurar e validar o deploy com segredos novos e próprios. Não exponha o servidor de desenvolvimento à internet.

- [x] Fazer `DEBUG` vir exclusivamente do ambiente, falso por padrão e proibido fora de desenvolvimento; testar que `/console` não está disponível. Criar entrypoint WSGI explícito e documentar inicialização via Waitress/Gunicorn.
- [x] Remover chaves e segredos padrão. Exigir `SECRET_KEY` e chave de digitalização; rejeitar valores fracos conhecidos em produção.
- [ ] Rotacionar qualquer segredo que possa ter sido utilizado anteriormente antes de liberar o ambiente.
- [x] Corrigir o `next` do login: aceitar apenas caminhos locais; rejeitar URL absoluta, esquema/protocolo-relative e entradas malformadas.
- [x] Aplicar autorização por papel no servidor para cadastro, operação, consulta, relatórios, SAC e gestão de usuários; bloquear troca de escopo fora do distribuidor atribuído.
- [x] Restringir backup completo a administradores; registrar sucesso e negação com usuário, data/hora e resultado, sem incluir os dados exportados no log.
- [x] Exigir a chave da API de digitalização antes de processar o payload; chave ausente, incorreta ou não configurada resulta em 401.
- [x] Proteger formulários, logout, exportação e chamadas AJAX com CSRF; exigir token no servidor.
- [x] Remover senhas fixas do seed; exigir senha inicial por ambiente e rejeitar senha seed ausente/fraca ao inicializar banco vazio.
- [x] Bloquear credenciais legadas conhecidas: exigir rotação administrativa antes do boot e desativar contas seed não-administrativas ainda usando a senha padrão antiga.

**Critérios de saída P0**

- Nenhum dos três achados críticos pode ser reproduzido: debugger/console inacessível, credencial padrão não autentica e modo debug desligado.
- Redirecionamento externo é rejeitado; POST sem CSRF é rejeitado.
- Testes de autorização negativos comprovam `403` para cada ação proibida, para usuário autenticado sem papel, inclusive por chamada HTTP direta.
- Usuário não-administrador não baixa backup; chave padrão/ausente da API não autoriza. Sem achados críticos ou altos abertos.

### P1 — Sessões, autenticação e hardening HTTP (3–5 dias)

- [ ] Definir política de senha proporcional ao risco: comprimento adequado, bloqueio de senhas comuns/vazadas quando viável e feedback seguro. Avaliar MFA primeiro para administradores e contas privilegiadas; não impor expiração periódica arbitrária sem requisito de risco.
- [ ] Adicionar rate limit e proteção contra tentativa automatizada no login/API, com resposta consistente e sem permitir bloqueio abusivo de contas como vetor de negação de serviço.
- [ ] Configurar duração de sessão e expiração por inatividade; invalidar sessão ao sair, trocar senha, desativar usuário ou mudar privilégios.
- [ ] Em HTTPS de produção, ativar cookies `Secure`, `HttpOnly` e `SameSite` apropriado. Configurar proxy confiável corretamente; não confiar em cabeçalhos encaminhados de qualquer origem.
- [ ] Implementar headers de segurança: CSP compatível com os templates, `X-Content-Type-Options`, `Referrer-Policy` e proteção contra framing via CSP `frame-ancestors` (ou `X-Frame-Options`). HSTS somente depois de HTTPS funcional em todo o domínio.
- [ ] Restringir tamanho e tipo de uploads de digitalização, validar conteúdo real, nomes e caminhos, e impedir gravação fora do diretório autorizado.

**Critérios de saída P1**

- Testes automatizados verificam flags de cookie em HTTPS, timeout/invalidação, rate limit e headers esperados.
- Upload excedente, tipo não permitido e tentativa de path traversal são rejeitados sem gravar arquivo fora da área de armazenamento.
- CSP não quebra fluxos legítimos; exceções devem ser explícitas e justificadas.

### P2 — Proteger dados e preparar operação de produção (1–2 semanas)

- [ ] Inventariar dados pessoais tratados (destinatários, endereços, CEP, códigos, ocorrências, digitalizações), finalidade, base legal, responsáveis, integrações e perfis que precisam de acesso.
- [ ] Aplicar menor privilégio também a consultas, relatórios, CSVs e escopos de distribuidor/cliente. Minimizar campos retornados e evitar dados pessoais em URLs, mensagens de erro, logs e telemetria.
- [ ] Definir retenção e descarte para registros operacionais, auditoria, arquivos digitalizados e backups, com processo verificável e compatível com obrigações legais/contratuais.
- [ ] Usar TLS em trânsito e criptografia em repouso para banco, arquivos e backups; guardar chaves separadas dos dados e documentar rotação e acesso.
- [ ] Fazer backup automatizado, cifrado e com acesso restrito; testar restauração em ambiente isolado e registrar RPO/RTO. Exportação manual não substitui backup protegido.
- [ ] Implantar PostgreSQL gerenciado/operado com controle de acesso e rede; introduzir migrations (ex.: Alembic) antes de evoluir schema em produção, em vez de depender de `create_all()`/ALTER improvisado.
- [ ] Rodar Flask por servidor WSGI apropriado atrás de proxy HTTPS; separar configuração, segredos e banco por ambiente; restringir rede e privilégios do processo.
- [ ] Adicionar monitoramento de disponibilidade e alertas de falha/atividade suspeita, sem coletar payloads pessoais. Documentar resposta a incidente, comunicação, contenção e recuperação.
- [ ] Publicar aviso de privacidade acessível no login e canal de contato; validar conteúdo, base legal, papéis de controlador/operador, contratos e prazos com responsável jurídico/privacidade.

**Critérios de saída P2**

- Checklist de deploy reproduzível; HTTPS obrigatório; banco e arquivos não expostos publicamente.
- Restauração de backup demonstrada e dentro dos RPO/RTO definidos.
- Matriz de acesso e inventário de dados aprovados pelos responsáveis de negócio/privacidade.
- Revisão de segurança independente sem achados críticos/altos; plano datado para os demais.

### P3 — Regressão contínua e escopo funcional (contínuo)

- [ ] Transformar os achados de segurança do JSON em testes de regressão na CI; incluir pelo menos um caso permitido e um negado por papel e por endpoint de escrita/exportação.
- [ ] Reexecutar QA de sistema, alfa, beta, segurança, conformidade e desempenho em ambiente próximo de produção, com dados sintéticos e perfis reais de privilégio.
- [ ] Revisar limites do teste de carga atual: volume, concorrência, duração, uso de banco, uploads, geração de relatórios e comportamento sob falhas. Definir SLOs antes de chamar performance de aprovada.
- [ ] Confirmar com a operação se os filtros de consulta removidos são regressão; priorizar importação por layout e tipos de lista conforme o comparativo.
- [ ] Decidir explicitamente se Financeiro, WMS, Telemarketing e demais módulos faltantes estão fora do produto atual ou entram em releases futuras. Não misturar paridade funcional com gate de segurança.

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

- **Piloto interno:** somente após P0; preferir dados sintéticos. Se dados pessoais forem indispensáveis, limitar rede e usuários, aprovar exceção formal e manter plano de reversão.
- **Beta externo:** P0 e P1 concluídos, matriz de papéis revisada e testes negativos verdes; operar apenas em HTTPS.
- **Produção com dados sensíveis:** P0–P2 concluídos; sem achados críticos/altos abertos; revisão independente, backup/restauração testados, processo de incidentes e revisão de privacidade aprovados.

**Decisão atual baseada nos anexos:** segurança **NO-GO** para internet pública ou dados reais. O piloto funcional é promissor, mas não deve ser confundido com autorização para produção.
