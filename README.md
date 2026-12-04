# Fast Mail ERP — Sistema Web de Gestão Logística e Encomendas

Aplicação web moderna e autodidática construída em **Python + Flask + SQLAlchemy**, com banco **SQLite** em desenvolvimento e estrutura compatível com **PostgreSQL** em produção.

## Funcionalidades Principais
- **Experiência Autodidática:** Guias colapsáveis *"Como usar esta tela"* em cada módulo, tooltips contextuais (`?`), empty states educativos, foco automático para leitor de código de barras e trilha de auditoria visível.
- **Cadastro:** Clientes, Produtos & Edições, Destinatários, Entregas (Completa, Somente Código, Insumos), Insumos, Distribuidores, Entregadores, Faixas de CEP (com exportação CSV), Transportadoras, Modalidades, Ciclos de Vida / Status e guia visual do relacionamento `Cliente → Produto → Edição → Faixa`.
- **Operação:** Coleta Individual via leitor (AJAX + contadores em tempo real), Listas (`Remessa`, `Entrega`, `Postagem`, `Devolução`, `Custódia`, `Telemarketing`, `ARs` e `Listas Automáticas`), Baixa de Entregas, Processamento de Lotes, Prestação de Contas, Atribuição de Postagem de AR e Análise de Cobertura por CEP.
- **Consulta:** Consulta integrada (Ativas, Histórico/Backup e Todas) com busca por `Cod. Entrega`, `Cod. Barras`, `Nome` e `Chave`, linha do tempo completa do ciclo de vida e cancelamento/exclusão auditada.
- **Relatórios (incl. AR's e Etiquetas):** `Listas`, `Performance` (6 visões), `Entregadores` (2 visões), `Movimentos` (8 visões com alternância Tabular/Gráfica e CSV), `SAC`, `Outros` (`Lotes de Baixa`, `Totalização por Cidade`), `AR's por Movimento`, `AR's Avulsos` (normalização e remoção de duplicados), `Etiquetas` e `Etiqueta Expedição` com códigos de barras Code39 em SVG vetorial.
- **SAC & Segurança:** Atendimento de ocorrências SAC, Gestão de Usuários, Perfis de Acesso, Troca de Senha e Trilha de Auditoria (`AuditLog`).

## Como Executar em Desenvolvimento

```bash
python -m pip install -r requirements.txt
$generated = python scripts\rotate_secrets.py
$env:SECRET_KEY = ($generated[0] -split "=", 2)[1]
$env:DIGITALIZACAO_API_KEY = ($generated[1] -split "=", 2)[1]
$env:INITIAL_ADMIN_PASSWORD = ($generated[2] -split "=", 2)[1]
$env:APP_ENV = "development"
$env:DEBUG = "false"
python app.py
```

Acesse `http://127.0.0.1:5000`. O banco SQLite (`instance/fastmail.db`) é criado vazio (apenas com os perfis de acesso e o usuário administrador inicial). A aplicação não inicia sem `SECRET_KEY` e `DIGITALIZACAO_API_KEY`; use valores fortes e exclusivos fora do desenvolvimento. `.env.example` documenta as variáveis, mas não é carregado automaticamente.

### Acesso Inicial
- **Administrador:** `ANA.SETUBAL` / senha definida em `INITIAL_ADMIN_PASSWORD` na primeira inicialização do banco.

*(Opcional: defina `SEED_DEMO_DATA=1` e `DEMO_USER_PASSWORD` antes de iniciar com banco novo caso deseje popular dados de demonstração.)*

## Produção via WSGI (Waitress)

Antes do deploy:
1. Pare as instâncias e gere valores novos para `SECRET_KEY`, `DIGITALIZACAO_API_KEY` e `INITIAL_ADMIN_PASSWORD`.
2. Armazene os segredos no cofre de produção ou em um arquivo `.env` local protegido e ignorado pelo Git; nunca os registre em logs ou no repositório.
3. Configure `APP_ENV=production`, `DEBUG=false` e `DATABASE_URL`. Para banco novo, forneça `INITIAL_ADMIN_PASSWORD`; se uma credencial seed legada for encontrada, o boot exige essa senha para rotacionar o administrador e desativa contas seed não-administrativas ainda usando a senha antiga.
4. Aplique `flask --app wsgi:app init-db` para migrations e seed inicial; em atualizações de schema, faça backup e execute `alembic upgrade head` antes de reiniciar o serviço. Migrations não são aplicadas automaticamente no boot.
5. Reinicie o serviço e valide login/API. A troca da `SECRET_KEY` invalida sessões assinadas existentes, mas a rotação da chave de API deve ser coordenada com os sistemas de digitalização.

No PowerShell, gere as linhas de configuração e copie-as para o gerenciador de segredos do deploy (não as publique em logs ou no controle de versão):
```powershell
python scripts\rotate_secrets.py | Set-Content -Encoding ascii .env
```

Configure no ambiente do serviço `APP_ENV=production`, `DEBUG=false`, `SECRET_KEY` e `DIGITALIZACAO_API_KEY`, além de `DATABASE_URL` para PostgreSQL, por exemplo `postgresql+psycopg://usuario:senha@host:5432/fastmail`. Codifique caracteres especiais da URL; não passe credenciais em logs ou argumentos de shell. SQLite em `instance/fastmail.db` continua sendo o padrão de desenvolvimento/testes. Os dois segredos precisam ter no mínimo 32 caracteres, diversidade suficiente e não podem ser valores conhecidos/fracos. `INITIAL_ADMIN_PASSWORD` é exigida somente ao criar o primeiro usuário em um banco vazio; use senha forte e exclusiva. Para `SEED_DEMO_DATA=1`, configure também `DEMO_USER_PASSWORD` forte. Nunca reutilize credenciais de demonstração em ambientes reais.

### Migrations reproduzíveis

O factory da aplicação não cria nem altera tabelas no boot. Para um banco novo, `flask --app wsgi:app init-db` aplica as migrations Alembic e cria o acesso inicial. Para ambientes existentes, faça backup e compare o schema com a migration inicial antes de qualquer alteração: use `alembic stamp head` somente se o schema já corresponder integralmente; se divergir, escreva/revise uma migration de transição. Depois execute `alembic upgrade head` no deploy e inicie o WSGI. Gere migrations com `alembic revision --autogenerate -m "descricao"` e revise o arquivo gerado antes de versioná-lo; nunca use `create_all()` nem alterações manuais de schema em produção. O `alembic.ini` usa a configuração `DATABASE_URL` do processo; não armazene a URL com credenciais no repositório.

### Backups e restauração isolada

Gere uma chave Fernet própria para backups e armazene-a em um cofre separado de `SECRET_KEY` e do banco:

```powershell
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
$env:BACKUP_ENCRYPTION_KEY = "<carregue do cofre, não registre no histórico>"
python scripts\backup_restore.py backup --output C:\backups\fastmail-20261203.fmb --uploads-dir C:\app\instance\uploads
python scripts\backup_restore.py restore --artifact C:\backups\fastmail-20261203.fmb --target C:\restore\verificacao
```

O script cria snapshot SQLite consistente ou usa `pg_dump`/`pg_restore` para PostgreSQL (instale os utilitários cliente compatíveis), inclui somente uploads apontados explicitamente e detecta alterações no diretório durante a cópia. Para coerência entre o estado do banco e o conjunto de arquivos, pause gravações/uploads ou use snapshots coordenados da infraestrutura. A restauração só aceita uma pasta nova cujo diretório pai já exista; proteja essa pasta com ACL/criptografia do host porque o banco restaurado e os uploads ficam descriptografados nela. Para restaurar um dump PostgreSQL de fato, informe também `--database-url` apontando para um banco novo/vazio e isolado; o destino não pode ser o banco de origem. O dump PostgreSQL extraído permanece em `database.dump` para verificação. A saída JSON informa idade do backup, duração e se o banco foi restaurado, sem dados pessoais nem URLs. Agende a execução em scheduler protegido, monitore o código de saída e teste restaurações regularmente; defina RPO/RTO operacionais antes de produção. A chave não é impressa pelo script; faça rotação com retenção segura das chaves necessárias para backups antigos.

`GET /healthz` retorna apenas `{"status":"ok"}` ou uma indisponibilidade genérica e verifica a conexão ao banco. O endpoint não expõe mensagens de driver, URLs nem conteúdo pessoal. Configure `ALERT_WEBHOOK_URL` HTTPS para alertas agregados de indisponibilidade, rajadas de 401/403/429 e falhas esperadas do CLI de backup; o payload não inclui rota, IP, usuário, requisição ou exceção. Sem webhook, os mesmos códigos e métricas limitadas são enviados ao logger sanitizado. Em múltiplos workers, agregue os logs/contadores no monitor central.

### Governança de dados, retenção e incidentes

Consulte [inventário de dados pessoais e matriz de acesso](docs/lgpd-inventario-acesso.md), [política de retenção e descarte](docs/retencao-descarte.md) e [runbook de incidentes e alertas](docs/resposta-incidentes.md). Os prazos são proposta técnica pendente de validação jurídica/negócio. `python scripts\retention_purge.py --dry-run` só exibe contagens; use `--execute` somente após aprovação operacional. `BACKUP_DIRECTORY` limita a verificação de backups locais `.fmb`; objetos remotos exigem lifecycle no provedor. A exportação administrativa JSON `/backup-exportar` não é cifrada e não substitui o backup `.fmb`.

As senhas de usuários devem ter 14–128 caracteres, pelo menos oito caracteres distintos e não podem corresponder à lista local de senhas comuns/conhecidas; não há regras de classes arbitrárias (maiúscula, número ou símbolo obrigatório). A aplicação limita tentativas de login por IP a 10 POSTs por 15 minutos e a API de digitalização a 120 POSTs por minuto; respostas limitadas usam HTTP 429 e `Retry-After`, sem bloqueio por conta. Sessões autenticadas expiram após 30 minutos sem atividade ou 12 horas no máximo e são invalidadas ao sair, trocar senha, desativar a conta ou alterar privilégios. O armazenamento de rate limit padrão (`memory://`) é apropriado para Waitress em processo único; para múltiplos workers, configure `RATELIMIT_STORAGE_URI` para armazenamento compartilhado, por exemplo Redis, e mantenha as credenciais do serviço no cofre de segredos.

Exemplo de inicialização em PowerShell a partir do `.env` local criado acima (para produção, prefira carregar os valores do cofre de segredos):
```powershell
Get-Content .env | ForEach-Object {
  $name, $value = $_ -split "=", 2
  Set-Item "Env:$name" $value
}
$env:APP_ENV = "production"
$env:DEBUG = "false"
$env:DATABASE_URL = "postgresql+psycopg://usuario:senha@host:5432/fastmail"
waitress-serve --host=127.0.0.1 --port=8000 wsgi:app
```

O entrypoint WSGI é `wsgi:app`. Waitress é apropriado para Windows; em Linux, um servidor Gunicorn pode carregar o mesmo entrypoint com `gunicorn --bind 127.0.0.1:8000 wsgi:app`. Execute atrás de um proxy HTTPS confiável e não exponha diretamente o servidor WSGI à internet.

### Hardening HTTP e uploads

Em produção, os cookies de sessão e remember usam `Secure`, `HttpOnly` e `SameSite=Lax`; `SESSION_COOKIE_SECURE=false` é somente para desenvolvimento/piloto local servido por HTTP. `TRUSTED_PROXY_COUNT=0` desabilita confiança em cabeçalhos encaminhados. Configure um valor positivo apenas quando o serviço estiver isolado atrás desse número exato de proxies confiáveis, cada um sobrescrevendo os cabeçalhos `X-Forwarded-*`. `ENABLE_HSTS=true` só deve ser ativado depois que HTTPS funcionar para todo o domínio; HSTS é enviado apenas em requisições consideradas HTTPS.

A CSP bloqueia recursos externos, framing, objetos e formulários externos. Os templates atuais usam scripts, handlers de eventos e estilos inline; por isso `script-src` e `style-src` mantêm a exceção `'unsafe-inline'`, que deve ser removida quando esses trechos forem migrados para arquivos/nonce/hash. Não há exceção para CDN. Uploads de digitalização têm limite de 10 MiB por arquivo e 15 MiB por requisição, aceitam somente PNG, JPEG, GIF, WEBP e PDF cujas assinaturas correspondem à extensão, e armazenam arquivos com nomes UUID sob `instance/uploads/digitalizacoes`.

Contas administrativas são obrigadas a configurar TOTP antes de acessar as demais rotas. No login, contas com MFA ativo precisam validar o segundo fator; códigos de recuperação são de uso único. A liberação do beta externo ainda depende de operação ponta a ponta em HTTPS e revisão da matriz de papéis. Não há expiração periódica arbitrária de senha; a política atual privilegia senhas fortes, bloqueio local de senhas comuns e invalidação de sessão após troca/alteração de privilégios.

### Proteção de dados e privacidade

Consultas e relatórios aplicam o escopo de distribuidor/cliente associado ao usuário. Pesquisas que podem conter nomes, CEPs ou códigos são enviadas por POST; relatórios e CSVs para perfis não administrativos omitem campos pessoais desnecessários. O SAC também limita ocorrências às entregas no escopo e reduz os campos exibidos/exportados. Logs de auditoria guardam identificador pseudônimo do usuário e resultado, não o resumo dinâmico nem o payload exportado; filtros de log mascaram campos identificáveis, tokens e códigos conhecidos, e as páginas de erro não retornam exceções ou stack traces.

O aviso público está disponível em `/privacidade` e usa `PRIVACY_CONTACT_EMAIL` como canal configurável. O texto é informativo e não substitui a validação pelo responsável jurídico/privacidade da organização, nem define prazos de retenção ou base legal.

## Testes Automatizados
```bash
python -m pip install -r requirements-dev.txt
python -m pytest
```
