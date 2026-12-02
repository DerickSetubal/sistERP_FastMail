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
4. Reinicie o serviço e valide login/API. A troca da `SECRET_KEY` invalida sessões assinadas existentes, mas a rotação da chave de API deve ser coordenada com os sistemas de digitalização.

No PowerShell, gere as linhas de configuração e copie-as para o gerenciador de segredos do deploy (não as publique em logs ou no controle de versão):
```powershell
python scripts\rotate_secrets.py | Set-Content -Encoding ascii .env
```

Configure no ambiente do serviço `APP_ENV=production`, `DEBUG=false`, `SECRET_KEY` e `DIGITALIZACAO_API_KEY`, além de `DATABASE_URL` para PostgreSQL. Os dois segredos precisam ter no mínimo 32 caracteres, diversidade suficiente e não podem ser valores conhecidos/fracos. `INITIAL_ADMIN_PASSWORD` é exigida somente ao criar o primeiro usuário em um banco vazio; use senha forte e exclusiva. Para `SEED_DEMO_DATA=1`, configure também `DEMO_USER_PASSWORD` forte. Nunca reutilize credenciais de demonstração em ambientes reais.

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

## Testes Automatizados
```bash
python -m pip install -r requirements-dev.txt
python -m pytest
```
