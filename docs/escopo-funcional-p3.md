# Matriz funcional P3: consulta, importação e módulos

## Evidências e limite desta análise

O levantamento abaixo foi feito sobre as rotas, modelos, templates e documentação disponíveis no repositório. Os arquivos `comparativo-logist-vs-web.html` e `qa-resultados.json`, citados no roadmap, não estão presentes neste workspace. Portanto, não é possível afirmar quais filtros específicos existiam no legado nem declarar uma regressão de paridade sem a evidência comparativa e confirmação da operação.

As decisões de escopo são propostas para priorização, não aceite de produto. A operação deve confirmar os layouts, filtros e tipos utilizados; produto/negócio deve aprovar módulos e releases.

## Filtros e comportamento observados

| Tela / rota | Filtros atuais no código | Observações e limites |
|---|---|---|
| Consulta de entregas — `POST /consulta/entregas` | `cod_barras`, `cod_entrega`, `nome`, `chave` e `page` | A tela permite busca por código de barras, código de entrega, nome do destinatário e chave. O código de barras tem precedência: quando informado, os demais campos não são aplicados. Os campos são enviados por POST, não na query string. A busca respeita o escopo do usuário e pagina até 25 entregas. |
| Consulta com perfil Atendimento SAC | `cod_barras`, `cod_entrega` e `page` | A rota limpa `nome` e `chave` para este perfil e a interface não mostra esses campos; é uma restrição de minimização de dados, não uma regressão presumida. |
| Listas operacionais — `GET /operacao/listas` | `entregador_id`, `situacao` | A consulta é escopada ao distribuidor/cliente do usuário. `LIBERADA` também inclui listas `FECHADA` no código. |
| Relatório de listas — `GET /relatorios/listas` | `tipo`, `distribuidor_id`, `entregador_id`, `situacao`, `dt_inicial`, `dt_final`; opção `export=csv` | Os filtros são aplicados ao relatório e o CSV herda o mesmo escopo. A lista de tipos do filtro inclui `REMESSA`, `ENTREGA`, `POSTAGEM`, `DEVOLUCAO`, `CUSTODIA`, `TELEMARKETING`, `ARS` e `AUTOMATICA`. |
| Consulta SAC — `POST /sac` com `action=search` | `status`, `q` | `q` busca protocolo, motivo, código de barras e nome do destinatário dentro do escopo. A resposta continua sujeita às minimizações por perfil. |
| Relatório SAC — `GET /relatorios/sac` | `status`, `cliente_id`, `dt_inicial`, `dt_final`; opção `export=csv` | A consulta filtra ocorrências somente das entregas visíveis ao usuário. |
| Demais relatórios | Variam por visão; há filtros de cliente/produto/edição, distribuidor, entregador, lote, status, região/UF e datas, conforme o relatório | A disponibilidade e semântica exatas devem ser confirmadas no formulário e no builder do relatório antes de comparar com o legado. CSV usa os filtros da visão. |

### Perguntas para confirmar eventual regressão

1. Fornecer a versão do comparativo e listar, por tela, o nome e a regra de cada filtro legado alegadamente removido.
2. Confirmar se a busca combinada por código de barras, código da entrega, destinatário e chave é necessária ou se a precedência atual do código de barras é adequada.
3. Confirmar se o perfil SAC precisa de algum filtro adicional; nomes e chaves estão hoje intencionalmente indisponíveis para esse perfil.
4. Confirmar se filtros por cidade/UF, produto, cliente, status, distribuidor, entregador e período devem existir na consulta principal ou somente em relatórios.
5. Validar se paginação e pesquisa via POST atendem o fluxo de operação. POST evita colocar valores pessoais em URLs; links/bookmarks não devem reintroduzir esses dados na query string.
6. Nomear os tipos de lista usados no legado, apresentar exemplos sintéticos dos arquivos e esclarecer quais geram mudanças de status ou eventos.

Até essas respostas chegarem, o roadmap mantém aberta a confirmação da operação. Não inventar filtros legados a partir de nomes ou imagens incompletas.

## Importação por layout e tipos de lista

Não foi encontrada rota de importação de arquivo CSV/XLSX de entregas ou listas. As ocorrências de `request.files` observadas são para digitalizações; `parse_bulk_codes` processa sequências de códigos em formulários, não um layout tabular completo.

Prioridade proposta:

1. **Importação de entregas por layout aprovado:** obter layout anonimizado da operação; documentar campos obrigatórios, normalização de CEP/códigos, vínculo de cliente/produto/edição/distribuidor, deduplicação, validação prévia e relatório de linhas rejeitadas. Começar com pré-visualização/dry-run e não gravar lote parcialmente válido sem regra de transação aprovada.
2. **Listas de entrega/remessa:** importar ou gerar listas a partir de entregas elegíveis, com vínculo e escopo de distribuidor, motorista/transportadora e confirmação de status. Validar código repetido, item já atribuído e reprocessamento idempotente.
3. **Tipos operacionais restantes:** somente após definir para cada tipo o layout, o responsável e a transição permitida de status/eventos. Ter um valor no enum/modelo não comprova que o fluxo completo de importação existe.
4. **Outros layouts legados:** priorizar após estimar frequência, volume, custo manual e risco de erro junto à operação.

No código há oito tipos catalogados para listas. O fluxo `/operacao/listas` cria listas `ENTREGA`; `/operacao/listas/automaticas` gera `AUTOMATICA`; há registros seed de `REMESSA`. Os demais tipos aparecem no catálogo/filtro e em regras de status, mas devem ser validados com operação antes de serem tratados como fluxos completos e disponíveis para criação/importação.

## Decisão de escopo funcional proposta

| Item | Decisão proposta | Evidência / condição |
|---|---|---|
| Cadastro, operação logística, consulta/rastreamento, relatórios, SAC, usuários/perfis e auditoria | **No escopo atual** | São os fluxos/telas anunciados no README e implementados em blueprints; permanecem sujeitos a RBAC, escopo e minimização de dados. |
| Listas `ENTREGA` e geração `AUTOMATICA` | **No escopo atual** | Os fluxos de criação e geração estão nas rotas de operação. |
| Financeiro completo (contas a pagar/receber, razão e faturamento) | **Release futura** | Há prestação de contas operacional, mas não evidência de módulo financeiro completo; priorizar apenas com requisito e dono de negócio. |
| WMS completo (endereçamento, recebimento, separação e inventário de armazém) | **Release futura** | Há cadastro/movimentação de insumos, o que não equivale a WMS. Exige processo, integração e estimativa próprios. |
| Telemarketing/CRM (campanhas, carteira e cadências de contato) | **Release futura** | `TELEMARKETING` aparece como tipo de lista, mas não foi identificada uma aplicação de campanhas/CRM completa. |
| Importação de entregas/listas por layout | **Release futura — prioridade proposta 1 e 2 acima** | Não foi encontrada rota de importação tabular; depende de layout e regras aprovados. |
| Paridade visual/funcional com telas antigas sem fluxo, risco ou usuário responsável confirmado | **Fora do escopo** | Não implementar somente para reproduzir legado. Reabrir se operação/produto apresentar evidência e caso de uso aprovado. |
| Demais módulos eventualmente listados no comparativo ausente | **Fora do escopo desta decisão até identificação** | Não é possível nomeá-los sem o artefato. Ao recebê-lo, classificá-los como release futura ou fora do produto com decisão registrada pela operação/negócio. |

Estas decisões não autorizam eliminar fluxos existentes nem substituem aprovação de produto. A priorização e os estados propostos para Financeiro, WMS, Telemarketing e importação precisam de validação formal.

## Relação com o gate de segurança

Paridade com o legado, novos filtros, layouts de importação ou novos módulos **não bloqueiam nem substituem o gate de segurança**. P0/P1/P2, autorização por papel e escopo, proteção de dados, migrations, backup/restauração, resposta a incidentes e revisão independente continuam sendo critérios próprios para beta/produção. O estado atual do gate está registrado em [roadmap-qa-seguranca.md](./roadmap-qa-seguranca.md).
