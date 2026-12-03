# Benchmark reproduzível e SLOs iniciais

## Objetivo e limites

`scripts/load_check.py` executa um benchmark HTTP pequeno e parametrizável para consulta, listagem, exportação CSV e API de digitalização. O tráfego de consulta e a imagem enviada pelo cenário de API são sintéticos; não use nomes, endereços, códigos ou digitalizações de pessoas reais.

O comando é intencionalmente limitado para não funcionar como gerador de carga irrestrito:

- Por padrão, só aceita `localhost` ou um endereço de loopback. Para um ambiente de teste autorizado, configure `LOAD_CHECK_ALLOWED_HOSTS` com os nomes exatos dos hosts aprovados; não há curingas e redirecionamentos HTTP não são seguidos.
- Limites máximos: 1.000 requisições, 8 workers, 10 requisições/segundo, 60 segundos de duração, timeout de 10 segundos e resposta de 10 MiB por requisição. O total de requisições dividido pela taxa também não pode ultrapassar 60 segundos.
- `POST` só é aceito para a consulta sintética (`consulta`) ou a API `scan_api`; `scan_api` exige `--allow-mutations`, até 50 requisições e uma base de teste descartável.
- O script não imprime URL completa, cabeçalhos, credenciais, corpo enviado ou resposta. O relatório contém somente parâmetros, rótulos, tamanhos, status e métricas agregadas.

Este é um benchmark de baixa intensidade para smoke/performance inicial, não um teste de estresse, soak ou capacidade máxima. Não aponte para produção nem para serviço sem autorização escrita. Testes maiores exigem plano aprovado, ambiente isolado, monitoramento e ferramenta/operação de carga dedicada.

## Como executar

Instale as dependências do projeto e inicie o WSGI no ambiente local ou de homologação. O exemplo abaixo consulta entregas por um código sintético, abre uma listagem e baixa um CSV. A rota de consulta é `POST` para manter filtros fora da URL e requer sessão autenticada e token CSRF. Injete Cookie, Referer e token por um gerenciador de segredos do ambiente; não os grave no repositório, no histórico do shell ou no relatório.

```powershell
$env:LOAD_CHECK_ALLOWED_HOSTS = "qa.fastmail.intra"
$env:LOAD_CHECK_HEADERS_JSON = '{"Cookie":"session=<sessao-de-teste>","Referer":"https://qa.fastmail.intra/consulta/entregas"}'
$env:LOAD_CHECK_CSRF_TOKEN = "<csrf-de-teste>"
$env:LOAD_CHECK_QUERY_BARCODE = "SYNTHETIC-BARCODE-001"

python scripts\load_check.py `
  --base-url https://qa.fastmail.intra `
  --route consulta=POST:/consulta/entregas `
  --route listing=GET:/operacao/listas `
  --route export=GET:/relatorios/entregadores/pendencias?export=csv `
  --requests 60 --duration-seconds 30 --concurrency 4 --rate-limit 2
```

`LOAD_CHECK_ALLOWED_HOSTS` recebe apenas o hostname, sem esquema ou porta. Se `--requests` e `--duration-seconds` forem usados juntos, a execução termina quando atingir o primeiro limite. Sem duração explícita, o teto interno continua sendo 60 segundos.

Para incluir a API de digitalização, aponte para um banco e diretório de uploads descartáveis que contenham uma entrega sintética com o código informado. Cada POST grava uma digitalização; o cenário não apaga os dados criados. Limite o teste e descarte/limpe o ambiente pelo procedimento aprovado.

```powershell
$env:LOAD_CHECK_API_KEY = "<chave-de-integracao-do-ambiente-de-teste>"
$env:LOAD_CHECK_API_BARCODE = "SYNTHETIC-SCAN-001"
$env:LOAD_CHECK_SCAN_BYTES = "1024"

python scripts\load_check.py `
  --base-url https://qa.fastmail.intra `
  --route scan_api=POST:/consulta/api/digitalizacao `
  --requests 10 --concurrency 2 --rate-limit 2 --allow-mutations
```

O corpo de imagem é JPEG sintético, sem pixels ou conteúdo pessoal. `LOAD_CHECK_SCAN_BYTES` aceita de 3 bytes a 1 MiB e tem padrão de 1 KiB. A chave é enviada apenas no cabeçalho `X-API-Key` e nunca aparece na saída.

## Métricas e publicação

O JSON de saída tem uma linha por execução:

- `latency_ms.p50`, `p95` e `p99`: percentis lineares das latências medidas por requisição, incluindo leitura do corpo HTTP;
- `status_counts`: respostas 2xx, 3xx, 4xx, 5xx e outros status;
- `transport_errors`: falhas de conexão/timeout; `response_limit_errors`: respostas cujo corpo excedeu o teto configurado;
- `error_rate`: proporção de respostas 4xx/5xx, falhas de transporte ou respostas truncadas;
- `response_bytes`, duração, parâmetros e as mesmas métricas por rótulo de rota.

Uma resposta 3xx é contada separadamente, não como erro. Para uma rota que deveria estar autenticada, 401/403/429 não são sucesso: corrija sessão, CSRF, escopo ou limite antes de interpretar latência. Poucas amostras tornam p99 instável; publique o número de requisições por rota. O script não persiste os resultados: arquive o JSON em local interno aprovado junto ao manifesto do teste.

Em cada execução, registre também:

1. data/hora e commit SHA da aplicação;
2. ambiente (local/homologação), SO, CPU/memória, workers WSGI, proxy e configuração de TLS;
3. banco/versão/configuração, volume de dados sintéticos e distribuição de estados;
4. rotas/rótulos, filtros sintéticos, tamanho exportado e tamanho do payload de digitalização;
5. requisições, concorrência, taxa máxima, duração, percentis, status, erros e alterações ambientais.

Não publique URL com parâmetros, Cookie, token CSRF, chave de API, payload, resposta, nome de destinatário ou qualquer identificador real. Use um conjunto sintético versionado e reproduzível; não copie a base de produção.

## SLOs iniciais propostos

São metas de referência para discussão, não resultados medidos nem compromisso aprovado. Devem ser validadas com operação/produto e medidas em ambiente próximo de produção, com o mesmo proxy, TLS, WSGI, banco, tamanho de dados e configuração de workers planejados.

| Indicador / cenário | Meta inicial proposta | Condição de medição |
|---|---:|---|
| Disponibilidade mensal do serviço | >= 99,5% em janela móvel de 30 dias | Monitor externo de `/healthz`; excluir manutenção apenas se comunicada e aprovada. O benchmark curto não comprova disponibilidade mensal. |
| Consulta de entrega (`POST /consulta/entregas`) | p95 <= 500 ms; p99 <= 1.000 ms | Sessão válida, busca por código sintético e conjunto de até 100 mil entregas. |
| Listagem operacional (`GET /operacao/listas`) | p95 <= 750 ms; p99 <= 1.500 ms | Escopo de usuário normal e até 10 mil listas com itens sintéticos. |
| Exportação CSV de relatório | p95 <= 2.000 ms; p99 <= 5.000 ms | Até 10 mil linhas e resposta <= 10 MiB; documentar relatório e filtros executados. |
| API de digitalização | p95 <= 1.000 ms; p99 <= 2.500 ms | Chave válida, banco/armazenamento de teste e arquivo JPEG sintético de 1 MiB; medir escrita e transação completas. |
| Erros HTTP 5xx e falhas de transporte | <= 0,5% combinados | Amostra autenticada sem falhas injetadas; separar por rota e publicar contagens. |
| Erros HTTP 4xx inesperados | <= 0,1% | Requisições válidas e autorizadas; invalid requests e rejeições de segurança são resultados separados, não devem ser mascarados. |
| Taxa total de erro da execução | <= 1,0% | Aplicar a definição do relatório; classificar 401/403/429 esperados à parte e corrigir qualquer autenticação inválida antes da execução. |

Para aprovar SLOs, repetir cada cenário em dados sintéticos representativos, realizar aquecimento, obter pelo menos 100 amostras por rota para uma primeira leitura e aumentar a amostra para avaliar p99. Executar a série de maior volume somente em janela autorizada, monitorando CPU, memória, pool/conexões, consultas lentas, I/O, filas, espaço em disco e alertas. Registrar baseline, degradações, limites e plano de rollback; não marcar metas como cumpridas com base apenas em teste local ou no drill SQLite.
