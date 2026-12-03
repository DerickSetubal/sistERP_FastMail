# Checklist reproduzível de deploy — produção

Este procedimento descreve a configuração e a sequência esperadas; não provisiona infraestrutura. Execute por ambiente (produção, homologação e desenvolvimento) com banco, credenciais, armazenamento, chaves e canais de alerta independentes. Não habilite dados sensíveis até cumprir os gates ao final.

## 1. Preparar ambiente e artefato

- [ ] Use uma release imutável do repositório, com revisão aprovada; instale dependências de `requirements.txt` em ambiente virtual isolado e registre a versão de Python e do artefato.
- [ ] Não versionar `.env`, dumps, uploads, chaves ou DSNs. Use secret manager/injeção de ambiente pelo serviço. Se um `.env` local for indispensável para desenvolvimento, mantenha-o fora do controle de versão, com ACL restrita; nunca use-o como configuração compartilhada de produção.
- [ ] Separe configuração, identidade de serviço, banco, Redis, diretórios de uploads, webhook e chaves por ambiente. Não copie segredos ou dados de produção para desenvolvimento/homologação.
- [ ] Execute `python -m pytest -q` no artefato antes do deploy. Não inicie `flask run` nem servidor de desenvolvimento em produção.
- [ ] Execute o WSGI com usuário de sistema dedicado, sem privilégios de administrador/root, diretório de trabalho e permissões mínimas, reinício supervisionado e logs centralizados com sanitização.

## 2. Provisionar PostgreSQL

- [ ] Crie PostgreSQL gerenciado/operado em rede privada; desative acesso público e restrinja firewall/security groups a partir das sub-redes do WSGI, migração, backup e monitoramento que realmente precisam conectar.
- [ ] Exija TLS no servidor PostgreSQL. O cliente deve validar CA e hostname (por exemplo, `sslmode=verify-full` com `sslrootcert` da CA aprovada); não aceitar `sslmode=disable`/`allow` em produção.
- [ ] Habilite criptografia em repouso do volume/serviço gerenciado e backups do provedor. Registre região, residência, operador e suboperadores no inventário; criptografia em trânsito não substitui proteção em repouso.
- [ ] Crie banco/roles independentes. Prefira uma role de migração proprietária do schema e role runtime sem DDL. Conceda à role runtime somente `CONNECT`, `USAGE` no schema, DML nas tabelas necessárias e `USAGE/SELECT` nas sequences; configure default privileges para objetos futuros da role de migração. Não use superuser na aplicação.
- [ ] Guarde as credenciais de migração, runtime e backup em entradas distintas no cofre. Rotacione-as sem registrá-las em shell history, argumentos de processo, logs ou tickets.
- [ ] Valide política de backup nativa do provedor, retenção, criptografia e acesso de restauração. O CLI local de retenção não administra snapshots do provedor.

Exemplo de formato de DSN (substitua valores no secret manager; não cole uma credencial real em comandos ou documentação):

```text
postgresql+psycopg://<runtime-user>:<secret>@<private-host>:5432/<database>?sslmode=verify-full&sslrootcert=<path-to-approved-ca>
```

Codifique caracteres reservados da URL. Armazene URLs de migração, runtime e restauração em variáveis separadas. A aplicação lê `DATABASE_URL`; durante migração/boot inicial injete a DSN da role migradora e, no serviço WSGI, injete a DSN restrita de runtime.

## 3. Configurar segredos e serviços

Configure pelo secret manager, no escopo do ambiente e da identidade que executa cada comando:

| Variável | Configuração de produção |
|---|---|
| `APP_ENV` / `DEBUG` | `production` / `false` |
| `SECRET_KEY` | Segredo forte, aleatório, exclusivo do ambiente; não reutilizar como chave de backup |
| `DIGITALIZACAO_API_KEY` | Chave forte e exclusiva; distribuir por canal seguro aos chamadores da API |
| `DATABASE_URL` | DSN PostgreSQL privada com TLS e CA/hostname validados; role migradora apenas na fase de migração |
| `BACKUP_ENCRYPTION_KEY` | Chave Fernet dedicada em cofre com ACL distinta do banco, artefatos e `SECRET_KEY`; o processo de backup e drill precisa lê-la |
| `DRILL_RESTORE_DATABASE_URL` | Somente para drill PostgreSQL: banco vazio, isolado, descartável, não produtivo e distinto da origem. Não definir no serviço WSGI |
| `BACKUP_DIRECTORY` | Diretório local restrito caso a retenção de `.fmb` locais seja usada; não substitui storage remoto |
| `ALERT_WEBHOOK_URL` | Endpoint HTTPS protegido como segredo; payload limitado a evento e métricas agregadas |
| `ALERT_THRESHOLD`, `ALERT_WINDOW_SECONDS`, `ALERT_COOLDOWN_SECONDS` | Valores positivos aprovados; padrão 5 eventos em 60 s e cooldown de 300 s |
| `RATELIMIT_STORAGE_URI` | Redis/armazenamento compartilhado com TLS e credenciais protegidas quando houver múltiplos workers |
| `PRIVACY_CONTACT_EMAIL` | Canal monitorado e aprovado para solicitações de privacidade/titulares |
| `TRUSTED_PROXY_COUNT` | Número exato de proxies confiáveis entre cliente e aplicação; `0` se não houver proxy confiável |
| `SESSION_COOKIE_SECURE` / `ENABLE_HSTS` | `true` para cookies em produção; iniciar HSTS desligado e ativá-lo somente após validar HTTPS ponta a ponta |

`HttpOnly` e `SameSite=Lax` são definidos pela aplicação. `SESSION_COOKIE_SECURE` deve permanecer ativo sob HTTPS. Configure o proxy para sobrescrever e normalizar `X-Forwarded-*`; nunca confie em cabeçalhos encaminhados fornecidos diretamente por clientes.

## 4. Aplicar schema e bootstrap

Execute migrations **antes** de iniciar ou direcionar tráfego ao novo release:

1. Faça backup cifrado e confirme que há caminho de restauração conhecido.
2. Injete `DATABASE_URL` da role migradora, segredos do ambiente e CA PostgreSQL no job de deploy restrito.
3. Para um banco novo, rode `flask --app wsgi:app init-db` uma vez para aplicar Alembic e criar o acesso administrativo inicial. Forneça `INITIAL_ADMIN_PASSWORD` por secret manager; nunca habilite credenciais seed padrão em produção.
4. Para atualização de schema, rode `alembic upgrade head` com o artefato revisado e monitore o código de saída. As migrations não rodam automaticamente no factory nem no start do WSGI.
5. Não use `create_all()`, SQL manual improvisado ou downgrade automático como estratégia de rollback. Planeje migration compatível/roll-forward ou restauração coordenada antes de cada release.
6. Para banco existente sem `alembic_version`, compare schema e backup; `alembic stamp head` só é permitido quando o schema corresponder integralmente à revisão.
7. Injete no WSGI a `DATABASE_URL` de runtime, com grants restritos. Não reutilize credencial de migração/superuser.

## 5. Iniciar atrás de proxy HTTPS

- [ ] Termine TLS no proxy/load balancer aprovado, redirecione HTTP para HTTPS e configure HSTS somente depois de validar certificado, hostname, cadeia, renovação e todas as rotas/origens necessárias.
- [ ] Faça o proxy remover/substituir os cabeçalhos encaminhados de entrada e definir os próprios `X-Forwarded-*`; ajuste `TRUSTED_PROXY_COUNT` ao número real de proxies. Não aceite conexão direta ao WSGI pela rede pública.
- [ ] Vincule o servidor WSGI a loopback/rede privada. Em Windows, use Waitress; em Linux, use Gunicorn ou servidor equivalente. Exemplos de entrypoint:

```powershell
waitress-serve --host=127.0.0.1 --port=8000 wsgi:app
```

```sh
gunicorn --bind 127.0.0.1:8000 wsgi:app
```

- [ ] Verifique na resposta HTTPS que cookies de sessão/remember têm `Secure`, `HttpOnly`, `SameSite=Lax`; confirme que HSTS só é emitido depois da decisão de habilitar `ENABLE_HSTS=true`.
- [ ] Use deploy progressivo: validar o novo processo e `/healthz`, autenticação, autorização/escopo, API, logs e métricas antes de trocar tráfego. Healthcheck verde prova conectividade básica ao banco, não prova autorização nem disponibilidade de integrações.
- [ ] Tenha procedimento de rollback/roll-forward que considere mudanças de schema, compatibilidade do release anterior, sessões e dados escritos durante a janela.

## 6. Backup, drill, alertas e monitoramento

- [ ] Agende o backup cifrado em scheduler protegido; inclua banco e diretório autorizado de uploads, coordene pausa de gravações ou snapshot consistente, restrinja leitura do `.fmb` e alerte por código de saída/falta de execução.
- [ ] Armazene a chave de backup separada e mantenha chaves antigas somente enquanto os artefatos dependentes forem retidos. O conteúdo restaurado fica descriptografado no destino temporário.
- [ ] Execute periodicamente o drill abaixo; guarde apenas o JSON de métricas em storage operacional restrito. Para PostgreSQL, crie banco descartável vazio e isolado em ambiente de teste/restauração, nunca a origem. A restauração o preenche; descarte-o depois, segundo o procedimento do provedor.
- [ ] Configure `ALERT_WEBHOOK_URL` HTTPS e teste indisponibilidade/falha usando dados sintéticos. Alertas cobrem falha de banco, rajadas de `401/403/429` e falhas previstas do CLI de backup. Contadores HTTP são por processo; centralize logs/métricas quando houver múltiplos workers.
- [ ] Monitore `/healthz`, código de saída e idade dos artefatos de backup, espaço de disco, falhas de job, latência/erros agregados e acesso aos segredos. Não encaminhe query strings, payloads, exceções ou credenciais aos alertas.
- [ ] Aprove RPO/RTO pelo negócio. O drill registra idade observada do ponto de backup no momento da validação e tempo observado de restauração; compare com metas formalmente aprovadas e com o pior caso medido. Um único drill não certifica o RPO de uma agenda que ainda não está operando.

Exemplo de execução agendada em PowerShell (carregue URLs e chave do cofre, não as coloque na linha de comando):

```powershell
python scripts\drill_restore.py `
  --uploads-dir C:\app\instance\uploads `
  --temp-parent C:\secure-temp `
  | Tee-Object -FilePath C:\ops\reports\restore-drill.json
if ($LASTEXITCODE -ne 0) { throw "Restore drill failed" }
```

`rpo_observed_seconds` é a idade do timestamp do backup no momento da verificação. `rto_observed_seconds` é tempo monotônico desde o início da restauração até a verificação de schema Alembic, consulta ao banco e uploads extraídos. O JSON contém somente status, tipo de banco, contagens e tempos; proteja o local de registro. Para origem PostgreSQL, defina `DRILL_RESTORE_DATABASE_URL` para o banco descartável antes de executar; o dump é aplicado de fato e o banco de destino permanece preenchido após o drill, devendo ser destruído pelo procedimento operacional aprovado. O diretório temporário contendo artefato e cópia restaurada é removido ao final.

## 7. Smoke test e decisão de liberação

- [ ] Confirmar TLS externo, renovação, redirecionamento, cookies, headers e ausência de acesso externo direto ao banco/WSGI.
- [ ] Confirmar migration aplicada, versão Alembic esperada, usuário runtime sem DDL e `/healthz` sem detalhes internos.
- [ ] Testar permissões por papel e escopo, exportações, digitalização/API, login/logout, limites de taxa e alertas sintéticos sem dados reais.
- [ ] Verificar que relatório de drill e logs não contêm DSN, chave, nome, e-mail, CEP, código ou conteúdo de arquivo.
- [ ] Confirmar que o inventário e matriz de acesso, bases legais e retenção foram aprovados pelos responsáveis; revisar fornecedores, contratos, residência e resposta a incidente.
- [ ] Confirmar MFA para contas administrativas/privilegiadas, revisão independente sem achados críticos/altos, exercício de incidente e teste real de restauração PostgreSQL.

**Bloqueio atual:** este documento é um artefato reproduzível, não evidência de infraestrutura provisionada. Não declarar produção com dados sensíveis liberada até concluir os itens de infraestrutura, privacidade/jurídico, MFA, revisão independente e drills reais com PostgreSQL dentro de RPO/RTO aprovados.
