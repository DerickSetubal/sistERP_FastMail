from __future__ import annotations

import secrets
from datetime import date, timedelta

from fastmail.extensions import db
from fastmail.models import (
    AuditLog,
    CicloVida,
    CicloVidaEtapa,
    Cliente,
    Destinatario,
    Distribuidor,
    Edicao,
    Entrega,
    EntregaEvento,
    Entregador,
    FaixaCep,
    FaixaCepItem,
    Insumo,
    Lista,
    ListaItem,
    Lote,
    Modalidade,
    Perfil,
    PrestacaoContas,
    Produto,
    SacOcorrencia,
    Transportadora,
    Usuario,
)


UNM_CARTA_COB_PRODUTOS = [
    ("UNM-PF-01", "UNM Carta Cob PF CP VCT 01"),
    ("UNM-PF-05", "UNM Carta Cob PF CP VCT 05"),
    ("UNM-PF-10", "UNM Carta Cob PF CP VCT 10"),
    ("UNM-PF-15", "UNM Carta Cob PF CP VCT 15"),
    ("UNM-PF-20", "UNM Carta Cob PF CP VCT 20"),
    ("UNM-PF-25", "UNM Carta Cob PF CP VCT 25"),
    ("UNM-PF-28", "UNM Carta Cob PF CP VCT 28"),
    ("UNM-PF-30", "UNM Carta Cob PF CP VCT 30"),
    ("UNM-PJ-01", "UNM Carta Cob PJ CP VCT 01"),
    ("UNM-PJ-05", "UNM Carta Cob PJ CP VCT 05"),
    ("UNM-PJ-10", "UNM Carta Cob PJ CP VCT 10"),
    ("UNM-PJ-15", "UNM Carta Cob PJ CP VCT 15"),
    ("UNM-PJ-20", "UNM Carta Cob PJ CP VCT 20"),
    ("UNM-PJ-25", "UNM Carta Cob PJ CP VCT 25"),
    ("UNM-PJ-28", "UNM Carta Cob PJ CP VCT 28"),
    ("UNM-PJ-30", "UNM Carta Cob PJ CP VCT 30"),
]


def _validate_bootstrap_password(password: str, name: str, testing: bool) -> None:
    if testing:
        return
    weak_passwords = {
        "password1234",
        "password12345",
        "fastmail123",
        "admin12345678",
        "changeme12345",
        "replace-with-a-unique-password-of-at-least-12-characters",
    }
    if (
        len(password) < 14
        or len(set(password)) < 8
        or password != password.strip()
        or password.lower() in weak_passwords
    ):
        raise RuntimeError(
            f"{name} deve ter pelo menos 14 caracteres, variedade suficiente "
            "e não pode ser uma senha comum."
        )


VILA_RICA_PRODUTOS = [
    ("VR-01", "CD Atlantic Ville"),
    ("VR-02", "CD Cidade Universitária"),
    ("VR-03", "CD Delta Ville"),
    ("VR-04", "CD Diplomata"),
    ("VR-05", "CD Garden Ville"),
    ("VR-06", "CD Golden Ville Vcto 05"),
    ("VR-07", "CD Jardim Residencial"),
    ("VR-08", "CD Loft Goya Vcto 05"),
    ("VR-09", "CD Mansão Orion"),
    ("VR-10", "CD Morada das Cores"),
    ("VR-11", "CD Novo Milenio"),
    ("VR-12", "CD Parque das Azaléias"),
    ("VR-13", "CD Portal da Praça"),
    ("VR-14", "CD Primula"),
    ("VR-15", "CD Residencial Maya"),
    ("VR-16", "CD Rosangela Carvalho"),
    ("VR-17", "CD Rose Mary Vcto 05"),
    ("VR-18", "CD San Diego"),
    ("VR-19", "CD Tito Barreiros"),
    ("VR-20", "CD Versatto Senador"),
    ("VR-21", "CD Victoria Residence"),
    ("VR-22", "CD Vila Amália"),
    ("VR-23", "CD Vila Bella"),
    ("VR-24", "CD Vila Imperial"),
    ("VR-25", "CD Villa Emilia Vcto 10"),
    ("VR-26", "CD Villa Felicitá"),
    ("VR-27", "CD Volare"),
    ("VR-28", "Cd Artemia Premium"),
    ("VR-29", "Cd Down Town Flat"),
    ("VR-30", "Cd Palm Garden"),
    ("VR-31", "Cd Quinta do Sol Ville II"),
    ("VR-32", "Cd Reserva Buriti"),
    ("VR-33", "Cd Seletto"),
    ("VR-34", "Cd Vivenda Solares CP"),
    ("VR-35", "Vila Rica - Entrega urgente"),
]


def _ensure_catalog_products(items: list[tuple[str, str]], cliente_id: int | None = None) -> int:
    created = 0
    today = date.today()
    for cod, nome in items:
        exists = Produto.query.filter((Produto.codigo == cod) | (Produto.nome == nome)).first()
        if exists:
            if cliente_id is not None and exists.cliente_id is None:
                exists.cliente_id = cliente_id
            continue
        p = Produto(
            codigo=cod,
            cliente_id=cliente_id,
            nome=nome,
            peso_padrao=0.08,
            valor_unitario=8.50,
            ativo=True,
        )
        db.session.add(p)
        db.session.flush()
        db.session.add(
            Edicao(
                produto_id=p.id,
                codigo=f"ED-{today.strftime('%Y%m')}",
                nome=f"Edição {today.strftime('%m/%Y')}",
                data_movimento=today,
                ativa=True,
            )
        )
        created += 1
    db.session.commit()
    return created


def ensure_unm_carta_cob_products(cliente_id: int | None = None) -> int:
    """Garante os produtos UNM Carta Cob PF/PJ CP VCT."""
    if cliente_id is None:
        cli = Cliente.query.filter(Cliente.nome.ilike("%união médica%")).first()
        cliente_id = cli.id if cli else None
    return _ensure_catalog_products(UNM_CARTA_COB_PRODUTOS, cliente_id=cliente_id)


def ensure_vila_rica_products(cliente_id: int | None = None) -> int:
    """Garante os produtos do cliente Vila Rica Adm de Condomínios."""
    if cliente_id is None:
        cli = Cliente.query.filter(Cliente.nome.ilike("%vila rica%")).first()
        cliente_id = cli.id if cli else None
    return _ensure_catalog_products(VILA_RICA_PRODUTOS, cliente_id=cliente_id)


def ensure_fast_lote_baixa(codigo: str = "FAST000547") -> Lote:
    """Garante a existência do lote padrão de baixa (entregues e devolvidos)."""
    lt = Lote.query.filter_by(codigo=codigo).first()
    if lt:
        return lt
    lt = Lote(
        codigo=codigo,
        tipo="BAIXA",
        situacao="ABERTO",
        observacao="Lote padrão de baixa (Entregues e Devolvidos)",
        criado_por="ANA.SETUBAL",
    )
    db.session.add(lt)
    db.session.commit()
    return lt


def seed_database(
    include_demo: bool = False,
    initial_admin_password: str | None = None,
    demo_user_password: str | None = None,
    testing: bool = False,
) -> None:
    existing_users = Usuario.query.all()
    if existing_users:
        legacy_users = [
            user for user in existing_users if user.check_password("fastmail123")
        ]
        if not legacy_users:
            return

        legacy_admins = [
            user for user in legacy_users if user.has_role("Administrador")
        ]
        if legacy_admins:
            if not initial_admin_password:
                raise RuntimeError(
                    "Uma credencial administrativa legada foi encontrada. "
                    "Defina INITIAL_ADMIN_PASSWORD forte para rotacioná-la antes de iniciar."
                )
            _validate_bootstrap_password(
                initial_admin_password, "INITIAL_ADMIN_PASSWORD", testing
            )

        for user in legacy_users:
            if user.has_role("Administrador"):
                user.set_password(initial_admin_password)
            else:
                user.set_password(secrets.token_urlsafe(48))
                user.ativo = False
        db.session.commit()
        return

    if not initial_admin_password:
        raise RuntimeError(
            "Defina INITIAL_ADMIN_PASSWORD antes de inicializar o usuário administrador."
        )
    _validate_bootstrap_password(initial_admin_password, "INITIAL_ADMIN_PASSWORD", testing)
    if include_demo:
        if not demo_user_password:
            raise RuntimeError(
                "Defina DEMO_USER_PASSWORD para criar os usuários de demonstração."
            )
        _validate_bootstrap_password(demo_user_password, "DEMO_USER_PASSWORD", testing)

    # 1. Perfis de acesso (estrutura base do sistema)
    perfis_data = [
        ("Administrador", "Acesso total a todos os módulos, segurança e auditoria", "all"),
        ("Operador Logístico", "Cadastro, operação de coleta, listas, baixas, consulta e relatórios", "cadastro,operacao,consulta,relatorios,sac"),
        ("Atendimento SAC", "Consulta de entregas, abertura e tratativa de ocorrências SAC", "consulta,sac,relatorios"),
        ("Conferente / Baixa", "Coleta individual, listas e baixa de entregas", "operacao,consulta"),
        ("Cliente Portal", "Consulta e relatórios restritos ao cliente vinculado", "consulta,relatorios"),
    ]
    perfis: dict[str, Perfil] = {}
    for nome, desc, perms in perfis_data:
        p = Perfil(nome=nome, descricao=desc, permissoes=perms)
        db.session.add(p)
        perfis[nome] = p
    db.session.flush()

    # Usuário administrador inicial para permitir o primeiro acesso ao sistema vazio
    u_admin = Usuario(
        codigo="1",
        username="ANA.SETUBAL",
        nome_completo="Ana Setúbal",
        email="ana.setubal@fastmail.com.br",
        perfil_id=perfis["Administrador"].id,
        distribuidor_id=None,
        ativo=True,
    )
    u_admin.set_password(initial_admin_password)
    db.session.add(u_admin)
    db.session.flush()
    ensure_unm_carta_cob_products()

    if not include_demo:
        db.session.commit()
        return

    # 2. Distribuidores (baseado na tela 07_cadastro_distribuidores.png)
    d1 = Distribuidor(
        codigo="1",
        nome="Fast Mail",
        telefone1="(75) 3614-7803",
        telefone2="(75) 8838-7803",
        cidade="Feira de Santana",
        estado="BA",
        responsavel="Ana Setúbal",
        email="operacao@fastmail.com.br",
        ativo=True,
    )
    d2 = Distribuidor(
        codigo="2",
        nome="Fast Mail Salvador",
        telefone1="(71) 3321-4400",
        telefone2="(71) 99120-4400",
        cidade="Salvador",
        estado="BA",
        responsavel="Carlos Mendes",
        email="salvador@fastmail.com.br",
        ativo=True,
    )
    db.session.add_all([d1, d2])
    db.session.flush()
    u_admin.distribuidor_id = d1.id

    # 3. Clientes (baseado na tela 03_cadastro_clientes.png)
    clientes_seed = [
        ("69", "DSN Transportes Ltda", "12.345.678/0001-90", "(75) 3221-1010", "logistica@dsn.com.br", "Ricardo"),
        ("24", "Fast Mail Distribuidora Ltda", "23.456.789/0001-12", "(75) 3614-7803", "contato@fastmail.com.br", "Ana Setúbal"),
        ("39", "MSA - Franquia Ticket", "34.567.890/0001-23", "(71) 3450-2200", "msa@ticket.com.br", "Mariana"),
        ("9", "Mas Express Ltda", "45.678.901/0001-34", "(71) 3240-9090", "ops@masexpress.com.br", "Paulo"),
        ("45", "Performance Adm de Condominios Ltda", "56.789.012/0001-45", "(75) 3622-5544", "boleto@performanceadm.com.br", "Fernanda"),
        ("70", "União Médica de FSA", "67.890.123/0001-56", "(75) 3602-8000", "faturamento@uniaomedica.com.br", "Juliana"),
        ("21", "Vila Rica Adm de Condominios", "78.901.234/0001-67", "(75) 3625-1100", "adm@vilarica.com.br", "Roberto"),
    ]
    clientes: dict[str, Cliente] = {}
    for cod, nome, cnpj, tel, email, contato in clientes_seed:
        c = Cliente(codigo=cod, nome=nome, cnpj_cpf=cnpj, telefone=tel, email=email, contato=contato, ativo=True)
        db.session.add(c)
        clientes[cod] = c
    db.session.flush()

    # 4. Usuários adicionais de demonstração
    u_op = Usuario(
        codigo="2",
        username="OPERADOR.FSA",
        nome_completo="Lucas Almeida",
        email="lucas.almeida@fastmail.com.br",
        perfil_id=perfis["Operador Logístico"].id,
        distribuidor_id=d1.id,
        ativo=True,
    )
    u_op.set_password(demo_user_password)

    u_sac = Usuario(
        codigo="3",
        username="SAC.FASTMAIL",
        nome_completo="Beatriz Costa",
        email="sac@fastmail.com.br",
        perfil_id=perfis["Atendimento SAC"].id,
        distribuidor_id=d1.id,
        ativo=True,
    )
    u_sac.set_password(demo_user_password)

    db.session.add_all([u_op, u_sac])
    db.session.flush()

    # 5. Modalidades (baseado na tela 12_cadastro_modalidades.png)
    m_enc = Modalidade(codigo="5", nome="Encomendas", descricao="Entrega porta a porta de encomendas e documentos", ativo=True)
    m_ed3 = Modalidade(codigo="3", nome="Revista Mensal ED3", descricao="Distribuição mensal de periódicos até 3 tentativas", ativo=True)
    m_edg = Modalidade(codigo="4", nome="Revista Mensal EDG", descricao="Distribuição mensal corporativa", ativo=True)
    db.session.add_all([m_enc, m_ed3, m_edg])
    db.session.flush()

    # 6. Ciclos de Vida (baseado na tela 13_cadastro_ciclos_de_vida.png)
    cv1 = CicloVida(codigo="1", nome="1Entrega em 3 Tentativas", descricao="Ciclo padrão com até 3 tentativas antes de devolução", ativo=True)
    cv2 = CicloVida(codigo="4", nome="Boletos Devolvidos União", descricao="Ciclo específico para faturamento com devolução ágil", ativo=True)
    cv3 = CicloVida(codigo="3", nome="Door to Door", descricao="Ciclo expresso porta a porta", ativo=True)
    db.session.add_all([cv1, cv2, cv3])
    db.session.flush()

    etapas_padrao = [
        (1, "ARQUIVO_LOGICO", "Arquivo Lógico", "secondary", True, False, False, False),
        (2, "COLETADA", "Coletada", "indigo", False, False, False, False),
        (3, "EM_ROTA", "Em Rota", "warning", False, False, False, False),
        (4, "PENDENTE", "Pendente", "orange", False, False, True, False),
        (5, "ENTREGUE", "Entregue", "success", False, True, False, False),
        (6, "DEVOLVIDA", "Devolvida", "danger", False, False, False, True),
    ]
    for cv in (cv1, cv2, cv3):
        for ordem, cod, nome, cor, ini, fin, pend, dev in etapas_padrao:
            db.session.add(
                CicloVidaEtapa(
                    ciclo_vida_id=cv.id,
                    ordem=ordem,
                    codigo_status=cod,
                    nome=nome,
                    cor=cor,
                    eh_inicial=ini,
                    eh_final_entrega=fin,
                    eh_pendencia=pend,
                    eh_devolucao=dev,
                )
            )

    # 7. Faixas de CEP (baseado na tela 09_cadastro_faixas_cep.png)
    faixa_padrao = FaixaCep(codigo="1", nome="PADRAO", descricao="Tabela principal de cobertura regional e nacional", ativo=True)
    faixa_ssa = FaixaCep(codigo="2", nome="GRANDE SALVADOR", descricao="Roteiros expressos região metropolitana de Salvador", ativo=True)
    db.session.add_all([faixa_padrao, faixa_ssa])
    db.session.flush()

    faixa_itens = [
        (faixa_padrao.id, "44000000", "44099999", "FSA-01", "Feira de Santana", "BA", "Nordeste", 2, d1.id),
        (faixa_padrao.id, "44100000", "44199999", "FSA-02", "Feira de Santana", "BA", "Nordeste", 3, d1.id),
        (faixa_padrao.id, "40000000", "42999999", "SSA-01", "Salvador", "BA", "Nordeste", 2, d2.id),
        (faixa_padrao.id, "01000000", "19999999", "SP-CAP", "São Paulo", "SP", "Sudeste", 4, d1.id),
        (faixa_padrao.id, "20000000", "28999999", "RJ-CAP", "Rio de Janeiro", "RJ", "Sudeste", 4, d1.id),
        (faixa_padrao.id, "70000000", "73999999", "DF-01", "Brasília", "DF", "Centro-Oeste", 5, d1.id),
        (faixa_padrao.id, "80000000", "87999999", "PR-01", "Curitiba", "PR", "Sul", 5, d1.id),
        (faixa_padrao.id, "66000000", "68899999", "PA-01", "Belém", "PA", "Norte", 6, d1.id),
        (faixa_ssa.id, "40000000", "41999999", "SSA-EXP", "Salvador", "BA", "Nordeste", 1, d2.id),
    ]
    for fid, ci, cf, rot, cid, uf, reg, prz, did in faixa_itens:
        db.session.add(
            FaixaCepItem(
                faixa_id=fid,
                cep_inicial=ci,
                cep_final=cf,
                roteiro=rot,
                cidade=cid,
                estado=uf,
                regiao=reg,
                prazo_dias=prz,
                distribuidor_id=did,
            )
        )

    # 8. Transportadoras (baseado na tela 10_cadastro_transportadoras.png)
    t1 = Transportadora(
        codigo="1",
        nome="AJC EXPRESS LOGISTICA E TRANSPORTES LTDA",
        cnpj="11.222.333/0001-44",
        telefone="(75) 3612-9000",
        contato="André Santos",
        email="despacho@ajcexpress.com.br",
        ativo=True,
    )
    t2 = Transportadora(
        codigo="2",
        nome="Correios / SEDEX Corporativo",
        cnpj="34.028.316/0001-03",
        telefone="0800-725-0100",
        contato="Agência Central FSA",
        email="corp@correios.com.br",
        ativo=True,
    )
    db.session.add_all([t1, t2])
    db.session.flush()

    # 9. Entregadores
    entregadores_seed = [
        ("101", d1.id, "João Pedro Silva", "(75) 99101-1122", "(75) 3614-1100", "Moto CG 160", "FSA-01"),
        ("102", d1.id, "Marcos Vinícius Souza", "(75) 99202-3344", "(75) 3614-1101", "Fiorino Furgao", "FSA-02"),
        ("201", d2.id, "Rafael Oliveira Lima", "(71) 98811-5566", "(71) 3321-4410", "Moto Factor 150", "SSA-01"),
    ]
    entregadores: list[Entregador] = []
    for cod, did, nome, cel, tel, veic, rot in entregadores_seed:
        ent = Entregador(
            codigo=cod,
            distribuidor_id=did,
            nome=nome,
            celular=cel,
            telefone=tel,
            veiculo=veic,
            roteiro_padrao=rot,
            ativo=True,
        )
        db.session.add(ent)
        entregadores.append(ent)
    db.session.flush()

    # 10. Produtos & Edições (baseado na tela 04_cadastro_produtos.png)
    ensure_unm_carta_cob_products(clientes["70"].id)
    ensure_vila_rica_products(clientes["21"].id)
    produtos_seed = [
        ("719", None, "AG-Augusto Renoir SP", m_enc.id, cv3.id, faixa_padrao.id, 0.35),
        ("491", None, "AII-Alegria II CP", m_ed3.id, cv1.id, faixa_padrao.id, 0.25),
        ("427", None, "AII-Alegria II SP", m_ed3.id, cv1.id, faixa_padrao.id, 0.25),
        ("680", None, "ATV-Atlantic Ville Convites Expresso", m_enc.id, cv3.id, faixa_padrao.id, 0.15),
        ("801", clientes["70"].id, "Boletos Mensais União Médica", m_enc.id, cv2.id, faixa_padrao.id, 0.08),
        ("802", clientes["70"].id, "Carteirinha Beneficiário AR", m_enc.id, cv1.id, faixa_padrao.id, 0.10),
        ("803", clientes["45"].id, "Boletos Condominiais Performance", m_enc.id, cv1.id, faixa_padrao.id, 0.08),
        ("804", clientes["39"].id, "Kit Cartões Ticket Alimentação", m_enc.id, cv3.id, faixa_padrao.id, 0.12),
        ("805", clientes["21"].id, "Circulares Vila Rica", m_edg.id, cv1.id, faixa_padrao.id, 0.15),
    ]
    produtos: dict[str, Produto] = {}
    for cod, cli_id, nome, mod_id, cv_id, fx_id, peso in produtos_seed:
        p = Produto(
            codigo=cod,
            cliente_id=cli_id,
            nome=nome,
            modalidade_id=mod_id,
            ciclo_vida_id=cv_id,
            faixa_id=fx_id,
            peso_padrao=peso,
            valor_unitario=8.50,
            ativo=True,
        )
        db.session.add(p)
        produtos[cod] = p
    db.session.flush()

    today = date.today()
    edicoes: dict[str, Edicao] = {}
    for cod, prod in produtos.items():
        ed = Edicao(
            produto_id=prod.id,
            codigo=f"ED-{today.strftime('%Y%m')}",
            nome=f"Edição {today.strftime('%m/%Y')}",
            data_movimento=today - timedelta(days=3),
            data_vencimento=today + timedelta(days=7),
            ativa=True,
        )
        db.session.add(ed)
        edicoes[cod] = ed
    db.session.flush()

    # 11. Destinatários e Insumos
    dest_seed = [
        ("Maria Clara Ferreira", "44001-120", "Av. Getúlio Vargas", "1420", "Sala 302", "Centro", "Feira de Santana", "BA", "(75) 99111-2233", "FSA-01"),
        ("José Augusto Ribeiro", "44075-310", "Rua Castro Alves", "455", "", "Kalilândia", "Feira de Santana", "BA", "(75) 99222-3344", "FSA-01"),
        ("Condomínio Solar das Árvores", "44100-200", "Av. Eduardo Fróes da Mota", "880", "Portaria", "SIM", "Feira de Santana", "BA", "(75) 3622-0011", "FSA-02"),
        ("Clínica Saúde Plena Ltda", "40110-160", "Av. Sete de Setembro", "2100", "Andar 4", "Vitória", "Salvador", "BA", "(71) 3336-9090", "SSA-01"),
        ("Fernanda Lima Nogueira", "01310-100", "Av. Paulista", "1000", "Cj 81", "Bela Vista", "São Paulo", "SP", "(11) 98765-4321", "SP-CAP"),
        ("Roberto Carlos Vasconcelos", "20040-020", "Av. Rio Branco", "156", "Sl 1204", "Centro", "Rio de Janeiro", "RJ", "(21) 99988-7766", "RJ-CAP"),
    ]
    destinatarios: list[Destinatario] = []
    for nome, cep, end, num, comp, bai, cid, uf, tel, rot in dest_seed:
        dest = Destinatario(
            nome=nome, cep=cep, endereco=end, numero=num, complemento=comp,
            bairro=bai, cidade=cid, estado=uf, telefone=tel, roteiro=rot, ativo=True
        )
        db.session.add(dest)
        destinatarios.append(dest)

    insumos_seed = [
        ("INS-01", "Envelope Kraft A4 Padrão Fast Mail", "UN", 1250, 200),
        ("INS-02", "Etiqueta Térmica 10x15cm (Rolo 500)", "RL", 42, 10),
        ("INS-03", "Lacre de Segurança Numerado", "UN", 850, 150),
    ]
    insumos: list[Insumo] = []
    for cod, nome, un, est, est_min in insumos_seed:
        ins = Insumo(codigo=cod, nome=nome, unidade=un, estoque_atual=est, estoque_minimo=est_min, ativo=True)
        db.session.add(ins)
        insumos.append(ins)
    db.session.flush()

    # 12. Lotes e Listas iniciais
    lote1 = Lote(
        codigo=f"LT-{today.strftime('%Y%m%d')}-01",
        tipo="MOVIMENTO",
        cliente_id=clientes["70"].id,
        distribuidor_id=d1.id,
        situacao="PROCESSADO",
        observacao="Lote mensal de faturamento União Médica",
        criado_por="ANA.SETUBAL",
    )
    lote2 = Lote(
        codigo=f"LT-{today.strftime('%Y%m%d')}-02",
        tipo="BAIXA",
        cliente_id=clientes["45"].id,
        distribuidor_id=d1.id,
        situacao="FECHADO",
        observacao="Lote de baixa conferido",
        criado_por="OPERADOR.FSA",
    )
    lote_fast = Lote(
        codigo="FAST000547",
        tipo="BAIXA",
        cliente_id=clientes["70"].id,
        distribuidor_id=d1.id,
        situacao="ABERTO",
        observacao="Lote padrão de baixa (Entregues e Devolvidos)",
        criado_por="ANA.SETUBAL",
    )
    db.session.add_all([lote1, lote2, lote_fast])
    db.session.flush()

    lista_entrega = Lista(
        codigo=f"LST-ENT-{today.strftime('%m%d')}-01",
        tipo="ENTREGA",
        distribuidor_id=d1.id,
        entregador_id=entregadores[0].id,
        situacao="ABERTA",
        observacao="Rota Centro / Kalilândia",
        criada_por="ANA.SETUBAL",
    )
    lista_remessa = Lista(
        codigo=f"LST-REM-{today.strftime('%m%d')}-01",
        tipo="REMESSA",
        distribuidor_id=d2.id,
        transportadora_id=t1.id,
        situacao="FECHADA",
        observacao="Expedição diária para Salvador",
        criada_por="OPERADOR.FSA",
    )
    db.session.add_all([lista_entrega, lista_remessa])
    db.session.flush()

    # 13. Entregas de demonstração cobrindo todos os fluxos e relatórios
    samples = [
        ("100001", "FM000100001BR", "CHV-UNIAO-001", clientes["70"], produtos["801"], edicoes["801"], d1, entregadores[0], None, destinatarios[0], "ENTREGUE", "Entregue", True, False, 5, 4, 1, "Maria Clara Ferreira", "", "AR900100001BR", lote1, None),
        ("100002", "FM000100002BR", "CHV-UNIAO-002", clientes["70"], produtos["802"], edicoes["802"], d1, entregadores[0], None, destinatarios[1], "EM_ROTA", "Em Rota", False, False, 3, 2, None, "", "", "AR900100002BR", lote1, lista_entrega),
        ("100003", "FM000100003BR", "CHV-PERF-003", clientes["45"], produtos["803"], edicoes["803"], d1, entregadores[1], None, destinatarios[2], "PENDENTE", "Pendente", False, False, 4, 3, None, "", "Destinatário Ausente", "", lote2, None),
        ("100004", "FM000100004BR", "CHV-TKT-004", clientes["39"], produtos["804"], edicoes["804"], d2, entregadores[2], t1, destinatarios[3], "COLETADA", "Coletada", False, False, 2, 1, None, "", "", "AR900100004BR", lote1, lista_remessa),
        ("100005", "FM000100005BR", "CHV-VILA-005", clientes["21"], produtos["805"], edicoes["805"], d1, None, t2, destinatarios[4], "ARQUIVO_LOGICO", "Arquivo Lógico", False, False, 1, None, None, "", "", "", lote1, None),
        ("100006", "FM000100006BR", "CHV-UNIAO-006", clientes["70"], produtos["801"], edicoes["801"], d1, entregadores[0], None, destinatarios[5], "DEVOLVIDA", "Devolvida", True, False, 6, 5, 2, "", "Mudou-se", "", lote1, None),
        ("100007", "FM000100007BR", "CHV-TKT-007", clientes["39"], produtos["804"], edicoes["804"], d1, entregadores[1], None, destinatarios[0], "CUSTODIA", "Custódia", False, False, 7, 6, None, "", "Aguardando retirada na agência", "", lote1, None),
        ("100008", "FM000100008BR", "CHV-PERF-008", clientes["45"], produtos["803"], edicoes["803"], d1, None, None, destinatarios[1], "ARQUIVO_LOGICO", "Arquivo Lógico", False, False, 0, None, None, "", "", "", lote1, None),
        ("100009", "FM000100009BR", "CHV-UNIAO-009", clientes["70"], produtos["802"], edicoes["802"], d1, entregadores[0], None, destinatarios[2], "ENTREGUE", "Entregue", True, False, 2, 1, 0, "Portaria - Sr. Antônio", "", "AR900100009BR", lote2, None),
        ("100010", "FM000100010BR", "CHV-HIST-010", clientes["24"], produtos["680"], edicoes["680"], d1, entregadores[0], None, destinatarios[0], "ENTREGUE", "Entregue", True, True, 45, 44, 42, "Maria Clara Ferreira", "", "AR900100010BR", lote2, None),
    ]

    regiao_map = {"BA": "Nordeste", "SP": "Sudeste", "RJ": "Sudeste"}
    created_entregas: list[Entrega] = []
    for idx, (cod, bar, chv, cli, prod, ed, dist, ent_pes, transp, dest, st_cod, st_lbl, fin, hist, d_mov, d_col, d_bx, rec, mot, ar, lt, lst) in enumerate(samples, start=1):
        dt_mov = today - timedelta(days=d_mov)
        dt_col = (today - timedelta(days=d_col)) if d_col is not None else None
        dt_bx = (today - timedelta(days=d_bx)) if d_bx is not None else None
        e = Entrega(
            codigo_entrega=cod,
            codigo_barras=bar,
            identificacao=f"ID-{cod}",
            chave=chv,
            pre_nota=False,
            cliente_id=cli.id,
            produto_id=prod.id,
            edicao_id=ed.id,
            distribuidor_id=dist.id,
            entregador_id=ent_pes.id if ent_pes else None,
            transportadora_id=transp.id if transp else None,
            modalidade_id=prod.modalidade_id,
            ciclo_vida_id=prod.ciclo_vida_id,
            faixa_id=prod.faixa_id,
            destinatario_id=dest.id,
            destinatario_nome=dest.nome,
            cep=dest.cep.replace("-", ""),
            endereco=dest.endereco,
            numero=dest.numero,
            complemento=dest.complemento,
            bairro=dest.bairro,
            cidade=dest.cidade,
            estado=dest.estado,
            regiao=regiao_map.get(dest.estado, "Nordeste"),
            telefone=dest.telefone,
            roteiro=dest.roteiro,
            protocolo=idx,
            codigo_postagem_ar=ar,
            lote_id=lt.id if lt else None,
            lista_atual_id=lst.id if lst else None,
            peso=prod.peso_padrao,
            quantidade=1,
            nf_numero=f"NF-{1000 + idx}",
            nf_valor=45.00 + idx * 10,
            status_codigo=st_cod,
            status_label=st_lbl,
            finalizado=fin,
            arquivada_historico=hist,
            data_movimento=dt_mov,
            data_cadastro=dt_mov,
            data_coleta=dt_col,
            data_vencimento=dt_mov + timedelta(days=5),
            data_baixa=dt_bx,
            recebedor_nome=rec,
            motivo_ocorrencia=mot,
        )
        db.session.add(e)
        created_entregas.append(e)
    db.session.flush()

    # Eventos de ciclo de vida + itens de lista
    for e in created_entregas:
        db.session.add(
            EntregaEvento(
                entrega_id=e.id,
                status_codigo="ARQUIVO_LOGICO",
                status_label="Arquivo Lógico",
                descricao="Encomenda importada/cadastrada no sistema",
                local=e.cidade,
                lote_id=e.lote_id,
                usuario_nome="ANA.SETUBAL",
            )
        )
        if e.data_coleta:
            db.session.add(
                EntregaEvento(
                    entrega_id=e.id,
                    status_codigo="COLETADA",
                    status_label="Coletada",
                    descricao="Coleta física registrada no centro operacional",
                    local=e.distribuidor.nome if e.distribuidor else "Fast Mail",
                    usuario_nome="OPERADOR.FSA",
                )
            )
        if e.status_codigo not in ("ARQUIVO_LOGICO", "COLETADA"):
            db.session.add(
                EntregaEvento(
                    entrega_id=e.id,
                    status_codigo=e.status_codigo,
                    status_label=e.status_label,
                    descricao=e.motivo_ocorrencia or f"Atualização para {e.status_label}",
                    local=e.cidade,
                    lista_id=e.lista_atual_id,
                    usuario_nome="OPERADOR.FSA",
                )
            )
        if e.lista_atual_id:
            db.session.add(
                ListaItem(
                    lista_id=e.lista_atual_id,
                    entrega_id=e.id,
                    ordem=1,
                    adicionado_por="ANA.SETUBAL",
                )
            )

    # 14. Prestação de Contas e SAC
    db.session.add(
        PrestacaoContas(
            codigo=f"PC-{today.strftime('%Y%m')}-01",
            distribuidor_id=d1.id,
            entregador_id=entregadores[0].id,
            periodo_inicio=today - timedelta(days=7),
            periodo_fim=today,
            total_entregas=4,
            total_entregues=2,
            total_pendentes=1,
            total_devolvidas=1,
            valor_bruto=34.00,
            valor_repasse=17.00,
            situacao="CONFERIDA",
            observacao="Fechamento semanal rota Centro",
            criado_por="ANA.SETUBAL",
        )
    )

    db.session.add_all([
        SacOcorrencia(
            protocolo=f"SAC-{today.strftime('%Y%m%d')}-001",
            entrega_id=created_entregas[2].id,
            cliente_id=created_entregas[2].cliente_id,
            motivo="Reagendamento de Entrega",
            prioridade="ALTA",
            status="ABERTO",
            descricao="Condomínio solicitou entrega em horário comercial (08h-17h).",
            responsavel="SAC.FASTMAIL",
            aberto_por="SAC.FASTMAIL",
        ),
        SacOcorrencia(
            protocolo=f"SAC-{today.strftime('%Y%m%d')}-002",
            entrega_id=created_entregas[5].id,
            cliente_id=created_entregas[5].cliente_id,
            motivo="Confirmação de Endereço",
            prioridade="MEDIA",
            status="RESOLVIDO",
            descricao="Cliente confirmou mudança de endereço do beneficiário.",
            tratativa="Encaminhado para devolução ao remetente conforme ciclo.",
            responsavel="SAC.FASTMAIL",
            aberto_por="SAC.FASTMAIL",
        ),
    ])

    db.session.add(
        AuditLog(
            usuario_id=u_admin.id,
            usuario_nome="ANA.SETUBAL",
            acao="SEED_INICIAL",
            entidade="Sistema",
            entidade_id="1",
            resumo="Base inicial Fast Mail populada com dados operacionais de demonstração",
        )
    )

    db.session.commit()
