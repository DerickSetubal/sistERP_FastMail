from __future__ import annotations

import unittest

from config import TestConfig
from fastmail import create_app
from fastmail.extensions import db
from fastmail.models import AuditLog, Cliente, Entrega, Lista, Lote, Usuario
from fastmail.services.barcode import parse_bulk_codes, render_barcode_svg
from fastmail.services.coverage import clean_cep, lookup_cep_coverage


class FastMailAppTestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app(TestConfig)
        self.client = self.app.test_client()

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()

    def login(self, username: str = "ANA.SETUBAL", password: str = "fastmail123"):
        return self.client.post(
            "/auth/login",
            data={"username": username, "password": password},
            follow_redirects=True,
        )

    def test_auth_login_and_dashboard(self):
        resp = self.client.get("/", follow_redirects=False)
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/auth/login", resp.headers["Location"])

        resp = self.login()
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"ANA.SETUBAL", resp.data)
        self.assertIn(b"Painel Operacional", resp.data)
        for removed_label in [
            b"Entregas (Listagem)",
            b"Nova Entrega (Completa)",
            b"Entregas (Somente C",
            b"Entregas (Insumos)",
            b"Insumos (Estoque)",
            b"Faixas de CEP",
            b"Transportadoras",
            b"Atribui\xc3\xa7\xc3\xa3o de Postagem de AR",
            b"An\xc3\xa1lise de Cobertura (CEP)",
            b"Hist\xc3\xb3rico / Backup Integrado",
            b"Todas (Ativas + Hist\xc3\xb3rico)",
            b'title="Atendimento SAC"',
        ]:
            self.assertNotIn(removed_label, resp.data)

    def test_barcode_parser_and_svg(self):
        parsed = parse_bulk_codes("fm001\n FM002 , fm001; FM003\n\nfm002")
        self.assertEqual(parsed["codes"], ["FM001", "FM002", "FM003"])
        self.assertEqual(parsed["duplicates_removed"], 2)
        svg = str(render_barcode_svg("FM000100001BR"))
        self.assertIn("<svg", svg)
        self.assertIn("FM000100001BR", svg)

    def test_cep_coverage_lookup(self):
        with self.app.app_context():
            self.assertEqual(clean_cep("44001-120"), "44001120")
            cov = lookup_cep_coverage("44001-120")
            self.assertIsNotNone(cov)
            self.assertEqual(cov.roteiro, "FSA-01")
            self.assertIsNone(lookup_cep_coverage("99999-999"))

    def test_cadastros_routes_and_crud(self):
        self.login()
        # Listagem de cadastros
        for url in [
            "/cadastro/clientes",
            "/cadastro/produtos",
            "/cadastro/destinatarios",
            "/cadastro/entregas",
            "/cadastro/insumos",
            "/cadastro/distribuidores",
            "/cadastro/entregadores",
            "/cadastro/faixas-cep",
            "/cadastro/transportadoras",
            "/cadastro/modalidades",
            "/cadastro/ciclos-de-vida",
            "/cadastro/estrutura-relacionamento",
        ]:
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, f"Falha na rota {url}")

        # Criar cliente
        r = self.client.post(
            "/cadastro/clientes/salvar",
            data={"codigo": "999", "nome": "Cliente Teste Log", "ativo": "1"},
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Cliente Teste Log", r.data)

        # Criar entrega completa
        r = self.client.post(
            "/cadastro/entregas/nova",
            data={
                "codigo_barras": "FM999999999BR",
                "destinatario_nome": "Destinatario Teste",
                "cep": "44001-120",
                "endereco": "Rua Teste",
                "data_movimento": "2026-11-26",
            },
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"FM999999999BR", r.data)
        self.assertIn(b"FSA-01", r.data)

        # Somente código
        r = self.client.post(
            "/cadastro/entregas/somente-codigo",
            data={
                "codigos": "FM888001BR\nFM888002BR\nFM888001BR",
                "pre_nota": "1",
                "data_movimento": "2026-11-26",
            },
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"2 entrega(s) criada(s)", r.data)

    def test_operacao_coleta_listas_baixa_lotes_cobertura(self):
        self.login()
        # Coleta individual JSON
        r = self.client.post(
            "/operacao/coleta/bipar",
            json={"codigo": "FM000100005BR"},
        )
        self.assertEqual(r.status_code, 200)
        payload = r.get_json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["entrega"]["status_label"], "Coletada")

        # Lista de Entregues (motorista + ARs via Leitura de Documentos)
        r = self.client.post(
            "/operacao/listas",
            data={"entregador_id": "1"},
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Leitura de Documentos", r.data)

        with self.app.app_context():
            ultima_lista = Lista.query.order_by(Lista.id.desc()).first()
            lid = ultima_lista.id

        # Ler código novo com Cadastrar ao Ler ativo
        r_ler = self.client.post(
            f"/operacao/listas/{lid}/ler",
            json={"codigo": "AR777000111BR", "cadastrar_ao_ler": True},
        )
        self.assertEqual(r_ler.status_code, 200)
        data_ler = r_ler.get_json()
        self.assertTrue(data_ler["ok"])
        self.assertEqual(data_ler["total_documentos"], 1)

        # Ler código duplicado retorna em errors
        r_dup = self.client.post(
            f"/operacao/listas/{lid}/ler",
            json={"codigo": "AR777000111BR", "cadastrar_ao_ler": True},
        )
        self.assertFalse(r_dup.get_json()["ok"])
        self.assertEqual(len(r_dup.get_json()["errors"]), 1)

        # Link no nome do motorista na listagem
        r_list = self.client.get("/operacao/listas")
        self.assertIn(f'/operacao/listas/{lid}'.encode(), r_list.data)

        # Listas automáticas
        r = self.client.post(
            "/operacao/listas/automaticas",
            data={"agrupar_por": "roteiro", "status_origem": "COLETADA"},
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"lista(s) autom", r.data)

        # Baixa de entrega
        r = self.client.post(
            "/operacao/baixa",
            data={
                "codigos": "FM000100005BR",
                "novo_status": "ENTREGUE",
                "recebedor_nome": "Porteiro Marcos",
            },
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"1 entrega(s) atualizada(s)", r.data)

        # Análise de cobertura
        r = self.client.post(
            "/operacao/analise-cobertura",
            data={"ceps": "44001-120\n99999-000"},
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"FSA-01", r.data)
        self.assertIn(b"Sem Cobertura", r.data)

    def test_consulta_historico_e_cancelamento_auditado(self):
        self.login()
        # Busca no histórico integrado
        r = self.client.get("/consulta/entregas?escopo=historico&cod_barras=FM000100010BR")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"FM000100010BR", r.data)

        # Cancelamento auditado
        with self.app.app_context():
            ent = Entrega.query.filter_by(codigo_barras="FM000100008BR").first()
            eid = ent.id

        r = self.client.post(
            f"/consulta/entregas/{eid}/cancelar",
            data={"motivo": "Cancelamento teste unitario", "modo": "cancelar"},
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Cancelada", r.data)
        with self.app.app_context():
            log = AuditLog.query.filter_by(acao="ENTREGA_CANCELAR", entidade_id=str(eid)).first()
            self.assertIsNotNone(log)

    def test_relatorios_e_ars_etiquetas(self):
        self.login()
        urls = [
            "/relatorios/",
            "/relatorios/listas",
            "/relatorios/performance/situacao",
            "/relatorios/performance/prazo_pendencia",
            "/relatorios/performance/prazo_entrega",
            "/relatorios/performance/regioes",
            "/relatorios/performance/distribuidor",
            "/relatorios/performance/expedicao",
            "/relatorios/entregadores/pendencias",
            "/relatorios/entregadores/pendencias_cliente_produto",
            "/relatorios/movimentos/por_data",
            "/relatorios/movimentos/por_produtos",
            "/relatorios/movimentos/situacao",
            "/relatorios/movimentos/posicao_lotes",
            "/relatorios/movimentos/devolucoes",
            "/relatorios/movimentos/pendencias",
            "/relatorios/movimentos/cadastradas_dia",
            "/relatorios/movimentos/coletadas_dia",
            "/relatorios/sac",
            "/relatorios/outros/lotes_baixa",
            "/relatorios/outros/totalizacao_cidade",
            "/relatorios/ars-etiquetas/ars-movimento?visualizar=1&situacao=Todos&finalizado=Todos",
            "/relatorios/ars-etiquetas/etiquetas?visualizar=1&situacao=Todos&finalizado=Todos&imprimir_postagem=1",
        ]
        for url in urls:
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, f"Erro no relatório {url}")

        # ARs Avulsos
        r = self.client.post(
            "/relatorios/ars-etiquetas/ars-avulsos",
            data={"codigos": "FM000100001BR, CHV-UNIAO-002; FM000100001BR", "modelo_ar": "AR Padrão"},
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Duplicados removidos: <strong>1</strong>", r.data)
        self.assertIn(b"FM000100001BR", r.data)

        # Etiqueta Expedição
        r = self.client.post(
            "/relatorios/ars-etiquetas/etiqueta-expedicao",
            data={"codigo_barras": "FM000100004BR", "peso": "2.5", "volumes": "3"},
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Volume 1/3", r.data)
        self.assertIn(b"Volume 3/3", r.data)

    def test_seguranca_usuarios_e_restricao_acesso(self):
        self.login("ANA.SETUBAL", "fastmail123")
        r = self.client.get("/seguranca/usuarios")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"ANA.SETUBAL", r.data)

        r = self.client.get("/seguranca/auditoria")
        self.assertEqual(r.status_code, 200)

        # Troca para operador e valida 403 em /seguranca/usuarios
        self.client.get("/auth/logout")
        self.login("OPERADOR.FSA", "fastmail123")
        r = self.client.get("/seguranca/usuarios")
        self.assertEqual(r.status_code, 403)

    def test_sac_prestacao_insumos_postagem_e_exports(self):
        self.login("ANA.SETUBAL", "fastmail123")

        # SAC
        r = self.client.get("/sac")
        self.assertEqual(r.status_code, 200)
        r = self.client.post(
            "/sac",
            data={
                "action": "create",
                "codigo_busca": "FM000100001BR",
                "motivo": "Atraso na Entrega",
                "prioridade": "ALTA",
                "descricao": "Teste de abertura SAC",
            },
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Protocolo SAC", r.data)

        # Entrega Insumo (verifica baixa de estoque)
        r = self.client.post(
            "/cadastro/entregas/insumos",
            data={"insumo_id": "1", "quantidade": "5", "distribuidor_id": "1", "destinatario_nome": "Unidade Teste"},
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"estoque atualizado", r.data)

        # Postagem AR
        r = self.client.post(
            "/operacao/postagem-ar",
            data={"codigo_entrega": "FM000100008BR", "codigo_postagem_ar": "AR999888777BR"},
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"AR999888777BR", r.data)

        # Prestação de contas
        r = self.client.post(
            "/operacao/prestacao-contas",
            data={"action": "create", "distribuidor_id": "1", "valor_por_entrega": "5.00"},
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"PC-", r.data)

        # Exportação CSV de Movimentos e Faixa de CEP
        r_csv = self.client.get("/relatorios/movimentos/por_data?export=csv")
        self.assertEqual(r_csv.status_code, 200)
        self.assertIn("text/csv", r_csv.content_type)

        r_fx = self.client.get("/cadastro/faixas-cep/1/exportar")
        self.assertEqual(r_fx.status_code, 200)
        self.assertIn(b"FSA-01", r_fx.data)


class EmptyConfig(TestConfig):
    SEED_DEMO_DATA = False


class EmptyDatabaseTestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app(EmptyConfig)
        self.client = self.app.test_client()

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()

    def test_empty_system_renders_cleanly(self):
        with self.app.app_context():
            self.assertEqual(Cliente.query.count(), 0)
            self.assertEqual(Entrega.query.count(), 0)
            self.assertEqual(Lista.query.count(), 0)
            self.assertEqual(Lote.query.count(), 0)
            self.assertEqual(Usuario.query.count(), 1)

        r = self.client.post(
            "/auth/login",
            data={"username": "ANA.SETUBAL", "password": "fastmail123"},
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)

        for url in [
            "/",
            "/cadastro/clientes",
            "/cadastro/produtos",
            "/cadastro/destinatarios",
            "/cadastro/entregas",
            "/cadastro/entregas/nova",
            "/cadastro/entregas/somente-codigo",
            "/cadastro/entregas/insumos",
            "/cadastro/insumos",
            "/cadastro/distribuidores",
            "/cadastro/entregadores",
            "/cadastro/faixas-cep",
            "/cadastro/transportadoras",
            "/cadastro/modalidades",
            "/cadastro/ciclos-de-vida",
            "/operacao/coleta",
            "/operacao/listas",
            "/operacao/baixa",
            "/operacao/lotes",
            "/operacao/prestacao-contas",
            "/operacao/postagem-ar",
            "/operacao/analise-cobertura",
            "/consulta/entregas",
            "/relatorios/",
            "/relatorios/performance/situacao",
            "/relatorios/movimentos/por_data",
            "/relatorios/ars-etiquetas/ars-movimento?visualizar=1",
            "/relatorios/ars-etiquetas/etiquetas?visualizar=1",
            "/sac",
            "/seguranca/usuarios",
            "/seguranca/auditoria",
        ]:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, f"Erro em base vazia na rota {url}")


if __name__ == "__main__":
    unittest.main()
