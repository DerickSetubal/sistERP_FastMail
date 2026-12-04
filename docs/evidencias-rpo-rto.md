# Evidências operacionais de RPO/RTO

Este procedimento mede o drill de backup cifrado e restauração do Fast Mail ERP. Ele não cria a base de destino nem substitui a aprovação do negócio para os objetivos de continuidade.

## Metas iniciais propostas

Use estes limites como ponto de partida para homologação; confirme e aprove valores definitivos com responsáveis de negócio e operações antes de declarar produção:

| Métrica | Limite inicial proposto | Medição do drill |
|---|---:|---|
| RPO máximo | 86.400 segundos (24 horas) | Idade UTC do timestamp registrado no backup quando a restauração e as verificações terminam |
| RTO máximo | 14.400 segundos (4 horas) | Tempo monotônico desde o início da restauração até a verificação do banco, revisão Alembic e arquivos de upload |

O RPO observado é uma amostra do backup usado no drill, não uma garantia de que o agendamento esteja cumprindo esse intervalo. Verifique também a execução do backup, a idade do artefato mais recente e eventuais lacunas entre cópias. O RTO medido não inclui provisionamento do destino, aprovação de mudança, recuperação de credenciais ou redirecionamento de tráfego; inclua esses tempos no plano de continuidade.

## Preparação PostgreSQL

1. Injete `DATABASE_URL` da origem, `DRILL_RESTORE_DATABASE_URL` e `BACKUP_ENCRYPTION_KEY` pelo cofre no ambiente do operador. Não passe DSNs/chaves como argumentos nem as registre em logs.
2. Crie previamente uma base PostgreSQL descartável e vazia, por exemplo `fastmail_drill_restore`, em instância/rede de restauração isolada. A role de destino deve poder criar os objetos restaurados. A URL de destino deve apontar para uma base diferente da origem; o drill também recusa o mesmo host/porta/base mesmo se a role mudar.
3. Use PostgreSQL com TLS e ferramentas cliente compatíveis com o servidor (`pg_dump`/`pg_restore`; a imagem de backup do Compose é baseada em PostgreSQL 16). O processo valida que o alvo está vazio antes de restaurar. Ele não executa escrita na origem.
4. Reserve diretórios temporários e de evidência com ACL restrita, espaço suficiente e criptografia em repouso. A restauração preenche o banco descartável; descarte-o pelo procedimento aprovado após revisar a evidência.

## Comando do drill

Com as três variáveis acima já injetadas no processo pelo secret manager, execute no PowerShell a partir da raiz do repositório:

```powershell
python scripts\drill_restore.py `
  --uploads-dir C:\app\instance\uploads `
  --temp-parent C:\secure-temp `
  --json-report C:\secure-evidence\fastmail-rpo-rto.json `
  --max-rpo-seconds 86400 `
  --max-rto-seconds 14400
if ($LASTEXITCODE -ne 0) { throw "Backup/restore drill failed or exceeded its RPO/RTO limit" }
```

O comando não contém valores de DSN ou chaves. `--json-report` grava um documento sanitizado com timestamp UTC, engine, RPO/RTO observados, limites, estado de integridade, número de tabelas, revisão Alembic restaurada e veredito `PASS`/`FAIL`. Em falha operacional, o CLI tenta gravar um relatório `FAIL`, aciona o hook `backup_failure` com somente `action=restore` e retorna código diferente de zero. Exceder qualquer limite também gera `FAIL`, alerta e código diferente de zero.

O verificador compara a revisão Alembic da origem com a restauração, exige `alembic_version` e `entregas`, executa `SELECT 1` e valida uploads sem seguir links simbólicos. URLs, senhas, chaves e conteúdo pessoal não fazem parte do JSON nem da mensagem de falha. Restrinja o acesso ao arquivo de evidência; não inclua os valores das variáveis de ambiente em tickets ou relatórios.

Exemplo abreviado de uma evidência aprovada:

```json
{
  "recorded_at_utc": "2026-12-04T12:00:00+00:00",
  "engine": "postgresql",
  "integrity_check": "ok",
  "tables_verified": 18,
  "alembic_revision": "2a9d6c1f4b87",
  "rpo_observed_seconds": 42,
  "rto_observed_seconds": 95.231,
  "max_rpo_seconds": 86400,
  "max_rto_seconds": 14400,
  "verdict": "PASS"
}
```

## Registro de evidências

Mantenha uma linha por execução concluída, incluindo falhas. Guarde o JSON original em storage operacional restrito e registre aqui apenas metadados não pessoais:

| Data/hora UTC | Release/commit | Engine | Ambiente/ID da origem | ID do artefato | RPO observado (s) | Limite RPO (s) | RTO observado (s) | Limite RTO (s) | Tabelas | Revisão Alembic | Integridade | Veredito | Operador / referência |
|---|---|---|---|---|---:|---:|---:|---:|---:|---|---|---|---|
| A preencher após execução | — | PostgreSQL | — | — | — | 86400 | — | 14400 | — | — | — | — | — |

Não registre DSNs, senhas, chaves, nomes/e-mails de titulares, payloads, conteúdo de arquivos ou outros dados pessoais. Investigue qualquer `FAIL`, documente causa e ação corretiva e repita o drill antes de aprovar as metas. Guarde evidência de falha também; não substitua o resultado por um sucesso posterior sem preservar o histórico.
