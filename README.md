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
pip install -r requirements.txt
python app.py
```

Acesse `http://127.0.0.1:5000`. O banco SQLite (`instance/fastmail.db`) é criado vazio (apenas com os perfis de acesso e o usuário administrador inicial).

### Acesso Inicial
- **Administrador:** `ANA.SETUBAL` / senha `fastmail123`

*(Opcional: defina `SEED_DEMO_DATA=1` antes de iniciar com banco novo caso deseje popular dados de demonstração.)*

## Produção com PostgreSQL
Defina a variável de ambiente `DATABASE_URL`:
```bash
set DATABASE_URL=postgresql+psycopg://usuario:senha@host:5432/fastmail
set SECRET_KEY=sua-chave-secreta-forte
```

## Testes Automatizados
```bash
python -m unittest discover -s tests -v
```
