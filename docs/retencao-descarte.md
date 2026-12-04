# Política de retenção e descarte

**Status:** proposta operacional para validação do controlador, jurídico, encarregado, operação e financeiro. Os prazos são parâmetros técnicos iniciais, não substituem obrigações legais, contratuais, fiscais, trabalhistas, defesa de direitos ou legal hold.

## Prazos propostos

| Categoria | Prazo proposto | Ação |
|---|---:|---|
| Entregas em estado terminal (`ENTREGUE`, `DEVOLVIDA`, `CANCELADA` ou outro estado com `finalizado=true`) | 730 dias desde `data_baixa`, ou `data_movimento` quando não houver baixa | Excluir a entrega, eventos, itens de lista, ocorrências SAC e metadados de digitalizações relacionados. Não expurgar pendências (`finalizado=false`) |
| Auditoria | 730 dias desde `created_at` | Anonimizar usuário/referência, resumo, detalhes e IP; preservar somente ação, entidade, data e campos técnicos mínimos |
| Arquivos digitalizados | 180 dias depois do encerramento da entrega e da criação do arquivo | Excluir arquivo e metadado. Arquivos de entrega expurgada são removidos independentemente da idade do arquivo |
| Artefatos `.fmb` no diretório local configurado | 90 dias desde a última modificação | Excluir somente arquivos regulares `.fmb` diretamente dentro do diretório configurado; sem recursão |
| Backups em storage remoto/cofre | Definir no ciclo de vida do provedor; proposta inicial: 90 dias, com versões imutáveis e chave protegida | Não é apagado pelo CLI local; configurar e testar a política no provedor |
| Contas, destinatários mestres, clientes, distribuidores, entregadores, documentos contábeis e campos livres de listas/lotes | Não automatizado | Inventariar vínculo, reutilização e prazos legais; inativar acesso quando necessário e eliminar/anonimizar em procedimento aprovado |

Datas e prazos precisam ser confirmados antes de ativar `--execute` em produção. Não executar sobre itens sob investigação, litígio, auditoria, solicitação de titular ou obrigação de guarda; aplicar legal hold documentado. Se um registro estiver pendente, a rotina não o remove, independentemente da idade.

## Comando de expurgo

O script `scripts/retention_purge.py` usa os prazos acima como padrões configuráveis. A execução sem `--execute` é sempre **dry-run** e só apresenta contagens agregadas. O parâmetro `--dry-run` prevalece sobre `--execute` se ambos forem fornecidos. O comando não imprime identificadores, caminhos, nomes, conteúdo de auditoria, endereços ou segredos.

PowerShell — pré-visualizar:

```powershell
python scripts\retention_purge.py `
  --database-url $env:DATABASE_URL `
  --uploads-dir C:\app\instance\uploads\digitalizacoes `
  --backup-dir C:\backups `
  --dry-run
```

Após revisar e aprovar as contagens, executar explicitamente:

```powershell
python scripts\retention_purge.py `
  --database-url $env:DATABASE_URL `
  --uploads-dir C:\app\instance\uploads\digitalizacoes `
  --backup-dir C:\backups `
  --execute
```

`DATABASE_URL` pode vir do ambiente; `--database-url` é mostrado para tornar o alvo explícito. `--uploads-dir` deve ser a pasta de digitalizações autorizada, sem link simbólico. `--backup-dir` é opcional; se omitido, nenhum backup local é avaliado. `BACKUP_DIRECTORY` pode fornecer esse diretório ao processo. O comando só considera arquivos `.fmb` diretamente nesse diretório, não percorre subpastas nem apaga dumps JSON legados ou objetos remotos. Não apontar o diretório de uploads para uma raiz ampla.

O expurgo de arquivos usa caminhos relativos persistidos no banco, exige o prefixo `uploads/digitalizacoes`, rejeita traversal e links simbólicos e confina a operação à pasta autorizada. No modo `--execute`, digitalizações são movidas primeiro para `.retention-purge-quarantine` dentro da própria pasta, a transação do banco é confirmada e só então os arquivos em quarentena são removidos. Se a transação falhar, tenta restaurar os arquivos; se a exclusão física falhar, o comando retorna falha parcial e a próxima execução tenta remover os resíduos da quarentena. Proteja essa pasta e monitore o código de saída.

O processo é idempotente para registros já removidos e saída é JSON com contagens/modo. Execute em janela controlada, com backup válido, privilégios mínimos e revisão humana das contagens antes da primeira execução. Arquivos apagados logicamente não somem de backups antigos: aplicar também a retenção no storage e considerar que uma restauração pode reintroduzir dados já expurgados. Após restaurar, reexecutar a revisão de retenção antes de liberar o ambiente.

## Descarte seguro e evidência

- Banco: exclusão/anonimização lógica transacional. `AuditLog` mantém trilha mínima, substituindo usuário e resumo, limpando entidade vinculada, detalhes e IP.
- Digitalizações: verificar ACL restrita, criptografia do volume e proteção da quarentena. `unlink` não garante sobrescrita física em SSD, storage distribuído ou snapshots; usar expiração do provedor ou descarte criptográfico conforme a plataforma.
- Backups: cifrar com `BACKUP_ENCRYPTION_KEY` em cofre separado; restringir leitores e operadores; versionar chaves sem expor valores; testar restauração isolada e remover versões expiradas pelo lifecycle do storage.
- Falhas: preservar somente o JSON agregado de resultado e o código de saída. Investigar a causa em ambiente restrito sem copiar payload pessoal para tickets/chat/logs.
- Evidência: manter registro de execução com responsável, data, versão do script, ambiente, limites usados, contagens agregadas, código de saída e aprovação. Não incluir IDs de registros, nomes, caminhos de arquivo ou conteúdo.
