from __future__ import annotations

from datetime import datetime, date
from flask_login import UserMixin
from werkzeug.security import check_password_hash, generate_password_hash

from fastmail.extensions import db


def now_local() -> datetime:
    return datetime.now().replace(microsecond=0)


class Perfil(db.Model):
    __tablename__ = "perfis"

    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(60), unique=True, nullable=False)
    descricao = db.Column(db.String(200), default="")
    permissoes = db.Column(db.Text, default="all")

    usuarios = db.relationship("Usuario", back_populates="perfil")


class Distribuidor(db.Model):
    __tablename__ = "distribuidores"

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(20), unique=True, nullable=False)
    nome = db.Column(db.String(120), nullable=False)
    telefone1 = db.Column(db.String(30), default="")
    telefone2 = db.Column(db.String(30), default="")
    cidade = db.Column(db.String(80), default="")
    estado = db.Column(db.String(2), default="BA")
    responsavel = db.Column(db.String(80), default="")
    email = db.Column(db.String(120), default="")
    ativo = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=now_local, nullable=False)

    entregadores = db.relationship("Entregador", back_populates="distribuidor")


class Cliente(db.Model):
    __tablename__ = "clientes"

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(20), unique=True, nullable=False)
    nome = db.Column(db.String(140), nullable=False)
    cnpj_cpf = db.Column(db.String(24), default="")
    telefone = db.Column(db.String(30), default="")
    email = db.Column(db.String(120), default="")
    contato = db.Column(db.String(80), default="")
    observacoes = db.Column(db.Text, default="")
    ativo = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=now_local, nullable=False)

    produtos = db.relationship("Produto", back_populates="cliente")


class Usuario(UserMixin, db.Model):
    __tablename__ = "usuarios"

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(20), unique=True, nullable=False)
    username = db.Column(db.String(60), unique=True, nullable=False)
    nome_completo = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(120), default="")
    password_hash = db.Column(db.String(255), nullable=False)
    perfil_id = db.Column(db.Integer, db.ForeignKey("perfis.id"), nullable=False)
    distribuidor_id = db.Column(db.Integer, db.ForeignKey("distribuidores.id"), nullable=True)
    cliente_id = db.Column(db.Integer, db.ForeignKey("clientes.id"), nullable=True)
    ativo = db.Column(db.Boolean, default=True, nullable=False)
    last_login = db.Column(db.DateTime, nullable=True)
    mfa_enabled = db.Column(db.Boolean, default=False, nullable=False)
    mfa_secret_encrypted = db.Column(db.Text, nullable=True)
    mfa_recovery_codes_hash = db.Column(db.Text, nullable=True)
    mfa_enrolled_at = db.Column(db.DateTime, nullable=True)
    mfa_last_counter = db.Column(db.Integer, nullable=True)
    auth_version = db.Column(db.Integer, default=0, nullable=False)
    created_at = db.Column(db.DateTime, default=now_local, nullable=False)

    perfil = db.relationship("Perfil", back_populates="usuarios")
    distribuidor = db.relationship("Distribuidor")
    cliente = db.relationship("Cliente")

    @property
    def is_active(self):
        return self.ativo

    def set_password(self, raw_password: str) -> None:
        self.password_hash = generate_password_hash(raw_password)

    def check_password(self, raw_password: str) -> bool:
        return check_password_hash(self.password_hash, raw_password)

    def has_role(self, *roles: str) -> bool:
        if not self.perfil:
            return False
        if self.perfil.nome == "Administrador":
            return True
        return self.perfil.nome in roles


class Modalidade(db.Model):
    __tablename__ = "modalidades"

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(20), unique=True, nullable=False)
    nome = db.Column(db.String(100), nullable=False)
    descricao = db.Column(db.String(200), default="")
    ativo = db.Column(db.Boolean, default=True, nullable=False)


class CicloVida(db.Model):
    __tablename__ = "ciclos_vida"

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(20), unique=True, nullable=False)
    nome = db.Column(db.String(120), nullable=False)
    descricao = db.Column(db.String(255), default="")
    ativo = db.Column(db.Boolean, default=True, nullable=False)

    etapas = db.relationship(
        "CicloVidaEtapa",
        back_populates="ciclo_vida",
        order_by="CicloVidaEtapa.ordem",
        cascade="all, delete-orphan",
    )


class CicloVidaEtapa(db.Model):
    __tablename__ = "ciclos_vida_etapas"

    id = db.Column(db.Integer, primary_key=True)
    ciclo_vida_id = db.Column(db.Integer, db.ForeignKey("ciclos_vida.id"), nullable=False)
    ordem = db.Column(db.Integer, default=1, nullable=False)
    codigo_status = db.Column(db.String(40), nullable=False)
    nome = db.Column(db.String(80), nullable=False)
    cor = db.Column(db.String(20), default="secondary")
    eh_inicial = db.Column(db.Boolean, default=False)
    eh_final_entrega = db.Column(db.Boolean, default=False)
    eh_pendencia = db.Column(db.Boolean, default=False)
    eh_devolucao = db.Column(db.Boolean, default=False)

    ciclo_vida = db.relationship("CicloVida", back_populates="etapas")


class FaixaCep(db.Model):
    __tablename__ = "faixas_cep"

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(20), unique=True, nullable=False)
    nome = db.Column(db.String(100), nullable=False)
    descricao = db.Column(db.String(255), default="")
    ativo = db.Column(db.Boolean, default=True, nullable=False)

    itens = db.relationship(
        "FaixaCepItem",
        back_populates="faixa",
        order_by="FaixaCepItem.cep_inicial",
        cascade="all, delete-orphan",
    )


class FaixaCepItem(db.Model):
    __tablename__ = "faixas_cep_itens"

    id = db.Column(db.Integer, primary_key=True)
    faixa_id = db.Column(db.Integer, db.ForeignKey("faixas_cep.id"), nullable=False)
    cep_inicial = db.Column(db.String(8), nullable=False, index=True)
    cep_final = db.Column(db.String(8), nullable=False, index=True)
    roteiro = db.Column(db.String(40), nullable=False)
    cidade = db.Column(db.String(80), default="")
    estado = db.Column(db.String(2), default="BA")
    regiao = db.Column(db.String(30), default="Nordeste")
    prazo_dias = db.Column(db.Integer, default=3, nullable=False)
    distribuidor_id = db.Column(db.Integer, db.ForeignKey("distribuidores.id"), nullable=True)

    faixa = db.relationship("FaixaCep", back_populates="itens")
    distribuidor = db.relationship("Distribuidor")


class Transportadora(db.Model):
    __tablename__ = "transportadoras"

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(20), unique=True, nullable=False)
    nome = db.Column(db.String(140), nullable=False)
    cnpj = db.Column(db.String(24), default="")
    telefone = db.Column(db.String(30), default="")
    contato = db.Column(db.String(80), default="")
    email = db.Column(db.String(120), default="")
    ativo = db.Column(db.Boolean, default=True, nullable=False)


class Entregador(db.Model):
    __tablename__ = "entregadores"

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(20), unique=True, nullable=False)
    distribuidor_id = db.Column(db.Integer, db.ForeignKey("distribuidores.id"), nullable=False)
    nome = db.Column(db.String(120), nullable=False)
    celular = db.Column(db.String(30), default="")
    telefone = db.Column(db.String(30), default="")
    cpf = db.Column(db.String(20), default="")
    veiculo = db.Column(db.String(60), default="")
    roteiro_padrao = db.Column(db.String(40), default="")
    ativo = db.Column(db.Boolean, default=True, nullable=False)

    distribuidor = db.relationship("Distribuidor", back_populates="entregadores")


class Produto(db.Model):
    __tablename__ = "produtos"

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(20), unique=True, nullable=False)
    cliente_id = db.Column(db.Integer, db.ForeignKey("clientes.id"), nullable=True)
    nome = db.Column(db.String(140), nullable=False)
    modalidade_id = db.Column(db.Integer, db.ForeignKey("modalidades.id"), nullable=True)
    ciclo_vida_id = db.Column(db.Integer, db.ForeignKey("ciclos_vida.id"), nullable=True)
    faixa_id = db.Column(db.Integer, db.ForeignKey("faixas_cep.id"), nullable=True)
    peso_padrao = db.Column(db.Float, default=0.2)
    valor_unitario = db.Column(db.Float, default=0.0)
    ativo = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=now_local, nullable=False)

    cliente = db.relationship("Cliente", back_populates="produtos")
    modalidade = db.relationship("Modalidade")
    ciclo_vida = db.relationship("CicloVida")
    faixa = db.relationship("FaixaCep")
    edicoes = db.relationship("Edicao", back_populates="produto", cascade="all, delete-orphan")


class Edicao(db.Model):
    __tablename__ = "edicoes"

    id = db.Column(db.Integer, primary_key=True)
    produto_id = db.Column(db.Integer, db.ForeignKey("produtos.id"), nullable=False)
    codigo = db.Column(db.String(30), nullable=False)
    nome = db.Column(db.String(100), nullable=False)
    data_movimento = db.Column(db.Date, default=date.today, nullable=False)
    data_vencimento = db.Column(db.Date, nullable=True)
    ativa = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=now_local, nullable=False)

    produto = db.relationship("Produto", back_populates="edicoes")


class Destinatario(db.Model):
    __tablename__ = "destinatarios"

    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(140), nullable=False, index=True)
    cpf_cnpj = db.Column(db.String(24), default="")
    cep = db.Column(db.String(10), default="", index=True)
    endereco = db.Column(db.String(180), default="")
    numero = db.Column(db.String(20), default="")
    complemento = db.Column(db.String(80), default="")
    bairro = db.Column(db.String(80), default="")
    cidade = db.Column(db.String(80), default="")
    estado = db.Column(db.String(2), default="BA")
    telefone = db.Column(db.String(30), default="")
    email = db.Column(db.String(120), default="")
    roteiro = db.Column(db.String(40), default="")
    ativo = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=now_local, nullable=False)


class Insumo(db.Model):
    __tablename__ = "insumos"

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(20), unique=True, nullable=False)
    nome = db.Column(db.String(120), nullable=False)
    unidade = db.Column(db.String(20), default="UN")
    estoque_atual = db.Column(db.Integer, default=0, nullable=False)
    estoque_minimo = db.Column(db.Integer, default=10, nullable=False)
    ativo = db.Column(db.Boolean, default=True, nullable=False)


class InsumoMovimento(db.Model):
    __tablename__ = "insumos_movimentos"

    id = db.Column(db.Integer, primary_key=True)
    insumo_id = db.Column(db.Integer, db.ForeignKey("insumos.id"), nullable=False)
    cliente_id = db.Column(db.Integer, db.ForeignKey("clientes.id"), nullable=True)
    distribuidor_id = db.Column(db.Integer, db.ForeignKey("distribuidores.id"), nullable=True)
    tipo = db.Column(db.String(20), nullable=False)
    quantidade = db.Column(db.Integer, nullable=False)
    observacao = db.Column(db.String(255), default="")
    usuario_nome = db.Column(db.String(60), default="SISTEMA")
    created_at = db.Column(db.DateTime, default=now_local, nullable=False)

    insumo = db.relationship("Insumo")
    cliente = db.relationship("Cliente")
    distribuidor = db.relationship("Distribuidor")


class Lote(db.Model):
    __tablename__ = "lotes"

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(30), unique=True, nullable=False)
    tipo = db.Column(db.String(20), default="MOVIMENTO", nullable=False)  # MOVIMENTO | BAIXA
    cliente_id = db.Column(db.Integer, db.ForeignKey("clientes.id"), nullable=True)
    distribuidor_id = db.Column(db.Integer, db.ForeignKey("distribuidores.id"), nullable=True)
    situacao = db.Column(db.String(20), default="ABERTO", nullable=False)  # ABERTO | PROCESSADO | FECHADO
    observacao = db.Column(db.String(255), default="")
    criado_por = db.Column(db.String(60), default="SISTEMA")
    created_at = db.Column(db.DateTime, default=now_local, nullable=False)
    fechado_at = db.Column(db.DateTime, nullable=True)

    cliente = db.relationship("Cliente")
    distribuidor = db.relationship("Distribuidor")
    entregas = db.relationship("Entrega", back_populates="lote")


class Lista(db.Model):
    __tablename__ = "listas"

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(30), unique=True, nullable=False)
    tipo = db.Column(db.String(30), nullable=False)  # REMESSA, ENTREGA, POSTAGEM, DEVOLUCAO, CUSTODIA, TELEMARKETING, ARS, AUTOMATICA
    distribuidor_id = db.Column(db.Integer, db.ForeignKey("distribuidores.id"), nullable=True)
    entregador_id = db.Column(db.Integer, db.ForeignKey("entregadores.id"), nullable=True)
    transportadora_id = db.Column(db.Integer, db.ForeignKey("transportadoras.id"), nullable=True)
    situacao = db.Column(db.String(20), default="ABERTA", nullable=False)  # ABERTA | FECHADA
    observacao = db.Column(db.String(255), default="")
    criada_por = db.Column(db.String(60), default="SISTEMA")
    created_at = db.Column(db.DateTime, default=now_local, nullable=False)
    fechada_at = db.Column(db.DateTime, nullable=True)

    distribuidor = db.relationship("Distribuidor")
    entregador = db.relationship("Entregador")
    transportadora = db.relationship("Transportadora")
    itens = db.relationship("ListaItem", back_populates="lista", cascade="all, delete-orphan")


class Entrega(db.Model):
    __tablename__ = "entregas"

    id = db.Column(db.Integer, primary_key=True)
    codigo_entrega = db.Column(db.String(30), unique=True, nullable=False, index=True)
    codigo_barras = db.Column(db.String(60), unique=True, nullable=False, index=True)
    identificacao = db.Column(db.String(60), default="")
    chave = db.Column(db.String(60), default="", index=True)
    pre_nota = db.Column(db.Boolean, default=False, nullable=False)

    cliente_id = db.Column(db.Integer, db.ForeignKey("clientes.id"), nullable=True)
    produto_id = db.Column(db.Integer, db.ForeignKey("produtos.id"), nullable=True)
    edicao_id = db.Column(db.Integer, db.ForeignKey("edicoes.id"), nullable=True)
    distribuidor_id = db.Column(db.Integer, db.ForeignKey("distribuidores.id"), nullable=True)
    entregador_id = db.Column(db.Integer, db.ForeignKey("entregadores.id"), nullable=True)
    transportadora_id = db.Column(db.Integer, db.ForeignKey("transportadoras.id"), nullable=True)
    modalidade_id = db.Column(db.Integer, db.ForeignKey("modalidades.id"), nullable=True)
    ciclo_vida_id = db.Column(db.Integer, db.ForeignKey("ciclos_vida.id"), nullable=True)
    faixa_id = db.Column(db.Integer, db.ForeignKey("faixas_cep.id"), nullable=True)

    destinatario_id = db.Column(db.Integer, db.ForeignKey("destinatarios.id"), nullable=True)
    destinatario_nome = db.Column(db.String(140), default="", index=True)
    cep = db.Column(db.String(10), default="", index=True)
    endereco = db.Column(db.String(180), default="")
    numero = db.Column(db.String(20), default="")
    complemento = db.Column(db.String(80), default="")
    bairro = db.Column(db.String(80), default="")
    cidade = db.Column(db.String(80), default="", index=True)
    estado = db.Column(db.String(2), default="BA")
    regiao = db.Column(db.String(30), default="Nordeste")
    telefone = db.Column(db.String(30), default="")

    roteiro = db.Column(db.String(40), default="R01", index=True)
    protocolo = db.Column(db.Integer, nullable=True)
    codigo_postagem_ar = db.Column(db.String(50), default="", index=True)
    lote_recebido = db.Column(db.String(60), default="", nullable=False)
    lote_id = db.Column(db.Integer, db.ForeignKey("lotes.id"), nullable=True)
    lista_atual_id = db.Column(db.Integer, db.ForeignKey("listas.id"), nullable=True)

    peso = db.Column(db.Float, default=0.2)
    quantidade = db.Column(db.Integer, default=1)
    nf_numero = db.Column(db.String(40), default="")
    nf_valor = db.Column(db.Float, default=0.0)
    observacoes = db.Column(db.Text, default="")

    status_codigo = db.Column(db.String(40), default="ARQUIVO_LOGICO", nullable=False, index=True)
    status_label = db.Column(db.String(60), default="Arquivo Lógico", nullable=False)
    finalizado = db.Column(db.Boolean, default=False, nullable=False, index=True)
    arquivada_historico = db.Column(db.Boolean, default=False, nullable=False, index=True)
    eh_insumo = db.Column(db.Boolean, default=False, nullable=False)
    insumo_id = db.Column(db.Integer, db.ForeignKey("insumos.id"), nullable=True)

    data_movimento = db.Column(db.Date, default=date.today, nullable=False, index=True)
    data_cadastro = db.Column(db.Date, default=date.today, nullable=False, index=True)
    data_coleta = db.Column(db.Date, nullable=True, index=True)
    data_vencimento = db.Column(db.Date, nullable=True, index=True)
    data_baixa = db.Column(db.Date, nullable=True, index=True)
    data_postagem_ar = db.Column(db.Date, nullable=True)

    recebedor_nome = db.Column(db.String(120), default="")
    recebedor_doc = db.Column(db.String(40), default="")
    motivo_ocorrencia = db.Column(db.String(120), default="")

    created_at = db.Column(db.DateTime, default=now_local, nullable=False)
    updated_at = db.Column(db.DateTime, default=now_local, onupdate=now_local, nullable=False)

    cliente = db.relationship("Cliente")
    produto = db.relationship("Produto")
    edicao = db.relationship("Edicao")
    distribuidor = db.relationship("Distribuidor")
    entregador = db.relationship("Entregador")
    transportadora = db.relationship("Transportadora")
    modalidade = db.relationship("Modalidade")
    ciclo_vida = db.relationship("CicloVida")
    faixa = db.relationship("FaixaCep")
    destinatario = db.relationship("Destinatario")
    lote = db.relationship("Lote", back_populates="entregas")
    lista_atual = db.relationship("Lista", foreign_keys=[lista_atual_id])
    insumo = db.relationship("Insumo")
    eventos = db.relationship(
        "EntregaEvento",
        back_populates="entrega",
        order_by="EntregaEvento.created_at.desc(), EntregaEvento.id.desc()",
        cascade="all, delete-orphan",
    )
    sac_ocorrencias = db.relationship(
        "SacOcorrencia",
        back_populates="entrega",
        order_by="SacOcorrencia.created_at.desc()",
        cascade="all, delete-orphan",
    )
    lista_itens = db.relationship(
        "ListaItem",
        back_populates="entrega",
        order_by="ListaItem.adicionado_em.asc()",
        cascade="all, delete-orphan",
    )
    digitalizacoes = db.relationship(
        "EntregaDigitalizacao",
        back_populates="entrega",
        order_by="EntregaDigitalizacao.created_at.desc(), EntregaDigitalizacao.id.desc()",
        cascade="all, delete-orphan",
    )


class ListaItem(db.Model):
    __tablename__ = "listas_itens"

    id = db.Column(db.Integer, primary_key=True)
    lista_id = db.Column(db.Integer, db.ForeignKey("listas.id"), nullable=False)
    entrega_id = db.Column(db.Integer, db.ForeignKey("entregas.id"), nullable=False)
    ordem = db.Column(db.Integer, default=1)
    adicionado_em = db.Column(db.DateTime, default=now_local, nullable=False)
    adicionado_por = db.Column(db.String(60), default="SISTEMA")

    lista = db.relationship("Lista", back_populates="itens")
    entrega = db.relationship("Entrega", back_populates="lista_itens")


class EntregaDigitalizacao(db.Model):
    __tablename__ = "entregas_digitalizacoes"

    id = db.Column(db.Integer, primary_key=True)
    entrega_id = db.Column(db.Integer, db.ForeignKey("entregas.id"), nullable=False, index=True)
    nome_arquivo = db.Column(db.String(200), nullable=False)
    caminho_relativo = db.Column(db.String(255), nullable=False)
    mime_type = db.Column(db.String(80), default="image/jpeg")
    origem = db.Column(db.String(60), default="MANUAL")
    enviado_por = db.Column(db.String(60), default="SISTEMA")
    created_at = db.Column(db.DateTime, default=now_local, nullable=False)

    entrega = db.relationship("Entrega", back_populates="digitalizacoes")


class EntregaEvento(db.Model):
    __tablename__ = "entregas_eventos"

    id = db.Column(db.Integer, primary_key=True)
    entrega_id = db.Column(db.Integer, db.ForeignKey("entregas.id"), nullable=False)
    status_codigo = db.Column(db.String(40), nullable=False)
    status_label = db.Column(db.String(60), nullable=False)
    descricao = db.Column(db.String(255), default="")
    local = db.Column(db.String(100), default="")
    lista_id = db.Column(db.Integer, db.ForeignKey("listas.id"), nullable=True)
    lote_id = db.Column(db.Integer, db.ForeignKey("lotes.id"), nullable=True)
    usuario_nome = db.Column(db.String(60), default="SISTEMA")
    created_at = db.Column(db.DateTime, default=now_local, nullable=False)

    entrega = db.relationship("Entrega", back_populates="eventos")
    lista = db.relationship("Lista")
    lote = db.relationship("Lote")


class PrestacaoContas(db.Model):
    __tablename__ = "prestacoes_contas"

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(30), unique=True, nullable=False)
    distribuidor_id = db.Column(db.Integer, db.ForeignKey("distribuidores.id"), nullable=False)
    entregador_id = db.Column(db.Integer, db.ForeignKey("entregadores.id"), nullable=True)
    periodo_inicio = db.Column(db.Date, nullable=False)
    periodo_fim = db.Column(db.Date, nullable=False)
    total_entregas = db.Column(db.Integer, default=0)
    total_entregues = db.Column(db.Integer, default=0)
    total_pendentes = db.Column(db.Integer, default=0)
    total_devolvidas = db.Column(db.Integer, default=0)
    valor_bruto = db.Column(db.Float, default=0.0)
    valor_repasse = db.Column(db.Float, default=0.0)
    situacao = db.Column(db.String(20), default="ABERTA", nullable=False)  # ABERTA | CONFERIDA | APROVADA
    observacao = db.Column(db.String(255), default="")
    criado_por = db.Column(db.String(60), default="SISTEMA")
    created_at = db.Column(db.DateTime, default=now_local, nullable=False)

    distribuidor = db.relationship("Distribuidor")
    entregador = db.relationship("Entregador")


class SacOcorrencia(db.Model):
    __tablename__ = "sac_ocorrencias"

    id = db.Column(db.Integer, primary_key=True)
    protocolo = db.Column(db.String(30), unique=True, nullable=False)
    entrega_id = db.Column(db.Integer, db.ForeignKey("entregas.id"), nullable=False)
    cliente_id = db.Column(db.Integer, db.ForeignKey("clientes.id"), nullable=True)
    motivo = db.Column(db.String(100), nullable=False)
    prioridade = db.Column(db.String(20), default="MEDIA", nullable=False)  # BAIXA | MEDIA | ALTA
    status = db.Column(db.String(20), default="ABERTO", nullable=False)  # ABERTO | EM_ANALISE | RESOLVIDO
    descricao = db.Column(db.Text, default="")
    tratativa = db.Column(db.Text, default="")
    responsavel = db.Column(db.String(80), default="")
    aberto_por = db.Column(db.String(60), default="SISTEMA")
    created_at = db.Column(db.DateTime, default=now_local, nullable=False)
    resolvido_at = db.Column(db.DateTime, nullable=True)

    entrega = db.relationship("Entrega", back_populates="sac_ocorrencias")
    cliente = db.relationship("Cliente")


class AuditLog(db.Model):
    __tablename__ = "audit_logs"

    id = db.Column(db.Integer, primary_key=True)
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"), nullable=True)
    usuario_nome = db.Column(db.String(60), default="SISTEMA", nullable=False)
    acao = db.Column(db.String(40), nullable=False, index=True)
    entidade = db.Column(db.String(60), nullable=False, index=True)
    entidade_id = db.Column(db.String(40), default="")
    resumo = db.Column(db.String(255), nullable=False)
    detalhes_json = db.Column(db.Text, default="")
    ip_origem = db.Column(db.String(45), default="")
    created_at = db.Column(db.DateTime, default=now_local, nullable=False, index=True)
