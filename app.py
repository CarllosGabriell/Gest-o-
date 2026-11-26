import os
import re
import secrets
import smtplib
import ssl
import threading
from email.message import EmailMessage
from dotenv import load_dotenv
from flask_sqlalchemy import SQLAlchemy
from datetime import datetime, timezone, date, timedelta
from werkzeug.security import generate_password_hash, check_password_hash
from flask_jwt_extended import JWTManager, create_access_token, jwt_required, get_jwt_identity
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

from flask import Flask, request

def codigo_barras_valido(codigo):
    # Somente EAN-13: 13 dígitos e dígito verificador correto
    if not codigo.isdigit() or len(codigo) != 13:
        return False
    digitos = [int(d) for d in codigo]
    verificador = digitos.pop()
    soma = sum(d * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(digitos)))
    return (10 - soma % 10) % 10 == verificador

app = Flask(__name__)

load_dotenv()

app.config["SQLALCHEMY_DATABASE_URI"] = os.getenv("DATABASE_URL")

db = SQLAlchemy(app)
app.config["JWT_SECRET_KEY"] = os.getenv("JWT_SECRET_KEY")
app.config["JWT_ACCESS_TOKEN_EXPIRES"] = timedelta(hours=8)
jwt = JWTManager(app)
limiter = Limiter(get_remote_address, app=app)

class Usuario(db.Model):
    __tablename__ = "usuario"

    id_usuario = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(100), nullable=False)
    cpf = db.Column(db.String(100), nullable=False, unique=True)
    senha_hash = db.Column(db.String(200), nullable=False)
    email = db.Column(db.String(150))
    email_codigo_hash = db.Column(db.String(200))
    email_codigo_validade = db.Column(db.DateTime)
    

class Categoria(db.Model):
    __tablename__ = "categoria"

    id_categoria = db.Column(db.Integer, primary_key=True)
    nome_categoria = db.Column(db.String(100), nullable=False)
    descricao = db.Column(db.Text)

    def to_dict(self):
        return {
            "id_categoria": self.id_categoria,
            "nome_categoria": self.nome_categoria,
            "descricao": self.descricao,
            
        }
            
class Produto(db.Model):
    __tablename__ = "produto"

    id_produto = db.Column(db.Integer, primary_key=True)
    nome_produto = db.Column(db.String(100), nullable=False)
    codigo_barras = db.Column(db.String(100))
    descricao = db.Column(db.Text)
    id_categoria = db.Column(db.Integer, db.ForeignKey("categoria.id_categoria"), nullable=False)

    def to_dict(self):
        return {
            "id_produto": self.id_produto,
            "nome_produto": self.nome_produto,
            "codigo_barras": self.codigo_barras,
            "descricao": self.descricao,
            "id_categoria": self.id_categoria
        }
    
class Lote(db.Model):
    __tablename__ = "lote"

    id_lote = db.Column(db.Integer, primary_key=True)
    data_validade = db.Column(db.Date, nullable=False)
    quantidade = db.Column(db.Integer, nullable=False)
    data_cadastro = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    id_produto = db.Column(db.Integer, db.ForeignKey("produto.id_produto"))
    produto = db.relationship("Produto")

    def status(self):
        config = Configuracao.query.first()
        limite_dias = config.dias_alerta if config else 30

        dias_restantes = (self.data_validade - date.today()).days
        if dias_restantes < 0:
            return "vencido"
        elif dias_restantes <= limite_dias:
            return "vencendo"  
        else:
            return "válido"
        
    def to_dict(self):
        return {
            "id_lote": self.id_lote,
            "data_validade": self.data_validade.isoformat() if self.data_validade else None,
            "quantidade": self.quantidade,
            "data_cadastro": self.data_cadastro.isoformat() if self.data_cadastro else None,
            "nome_produto": self.produto.nome_produto,
            "id_produto": self.id_produto,
            "codigo_barras": self.produto.codigo_barras,
            "status": self.status()
        }    
class Configuracao(db.Model):
    __tablename__ = "configuracao"

    id_configuracao = db.Column(db.Integer, primary_key=True)
    dias_alerta = db.Column(db.Integer, nullable=False, default=30) 

@app.route("/configuracao", methods=["GET"])
@jwt_required()
def ver_configuracao():
    config = Configuracao.query.first()
    return {"dias_alerta": config.dias_alerta}

@app.route("/configuracao", methods=["PUT"])
@jwt_required()
def atualizar_configuracao():
    dados = request.get_json()
    config = Configuracao.query.first()
    config.dias_alerta = dados["dias_alerta"]
    db.session.commit()
    return {"dias_alerta": config.dias_alerta}       

@app.route("/cadastro", methods=["POST"])
def cadastro_usuario():
    dados = request.get_json()
    nome = dados["nome"]
    cpf = dados["cpf"]
    senha = dados["senha"]
    if len(senha) < 8:
        return "A senha precisa ter pelo menos 8 caracteres", 400
    if not any(c.isdigit() for c in senha) or not any(c.isalpha() for c in senha):
        return "A senha precisa conter letras e números", 400
    senha_hash = generate_password_hash(senha)
    novo_usuario = Usuario(nome=nome, cpf=cpf, senha_hash=senha_hash)
    db.session.add(novo_usuario)
    db.session.commit()
    return "Cadastrado!"

@app.route("/login", methods=["POST"])
@limiter.limit("5 per minute")
def login():
    dados = request.get_json()
    cpf = dados["cpf"]
    senha = dados["senha"]
    usuario = Usuario.query.filter_by(cpf=cpf).first()
    if usuario is None:
       return "CPF ou senha inválidos", 401
    if not check_password_hash(usuario.senha_hash, senha):
       return "CPF ou senha inválidos", 401
    token = create_access_token(identity=str(usuario.id_usuario))    
    return {"token": token, "nome": usuario.nome}

@app.route("/excluir_conta", methods=["DELETE"])
@jwt_required()
def excluir_conta():
    id_usuario_logado = get_jwt_identity()
    usuario = Usuario.query.get(id_usuario_logado)
    db.session.delete(usuario)
    db.session.commit()
    return "Conta excluída com sucesso"

@app.route("/cadastro_produto", methods=["POST"])
@jwt_required()
def cadastro_produto():
    dados = request.get_json() or {}
    nome_produto = (dados.get("nome_produto") or "").strip()
    codigo_barras = (dados.get("codigo_barras") or "").strip() or None
    descricao = dados.get("descricao")
    id_categoria = dados.get("id_categoria")

    if not nome_produto:
        return "Nome obrigatório", 400
    if not codigo_barras:
        return "Código de barras obrigatório", 400
    if not codigo_barras_valido(codigo_barras):
        return "Código de barras inválido", 400
    if Produto.query.filter_by(codigo_barras=codigo_barras).first():
        return "Código de barras já cadastrado", 409
    if id_categoria is None:
        return "Categoria obrigatória", 400

    novo_produto = Produto(
        nome_produto=nome_produto,
        codigo_barras=codigo_barras,
        descricao=descricao,
        id_categoria=id_categoria,
    )
    db.session.add(novo_produto)
    db.session.commit()
    return novo_produto.to_dict()

@app.route("/cadastro_categoria", methods=["POST"])
@jwt_required()
def cadastro_categoria():
    dados = request.get_json()
    nome = (dados.get("nome_categoria") or "").strip()
    if not nome:
        return "Informe o nome da categoria", 400
    if len(nome) > 100:
        return "O nome da categoria deve ter até 100 caracteres", 400

    # Se já existe uma categoria com esse nome (ignorando maiúsculas), reaproveita
    existente = Categoria.query.filter(
        db.func.lower(db.func.trim(Categoria.nome_categoria)) == nome.lower()
    ).first()
    if existente:
        return existente.to_dict()

    nova = Categoria(nome_categoria=nome)
    db.session.add(nova)
    db.session.commit()
    return nova.to_dict()

@app.route("/cadastro_lote", methods=["POST"])
@jwt_required()
def cadastro_lote():
    dados = request.get_json()
    data_validade = dados["data_validade"]
    quantidade = dados["quantidade"]
    id_produto = dados["id_produto"]
    novo_lote = Lote(data_validade=data_validade, quantidade=quantidade, id_produto=id_produto)
    db.session.add(novo_lote)
    db.session.commit()
    return "Lote Cadastrado!"

@app.route("/lista_produto", methods=["GET"])
@jwt_required()
def lista_produto():
    produtos_json = [unico.to_dict() for unico in Produto.query.all()]
    return produtos_json

@app.route("/lista_categoria", methods=["GET"])
@jwt_required()
def lista_categoria():
    categorias_json = [unico.to_dict() for unico in Categoria.query.all()]
    return categorias_json

@app.route("/lista_lote", methods=["GET"])
@jwt_required()
def lista_lote():
    status_filtro = request.args.get("status")
    lotes_json = [unico.to_dict() for unico in Lote.query.all()]
    if status_filtro:
        lotes_json = [lote_dict for lote_dict in lotes_json if lote_dict["status"] == status_filtro]
    return lotes_json

@app.route("/contagem_lotes", methods=["GET"])
@jwt_required()
def contagem_lotes():
    config = Configuracao.query.first()
    limite_dias = config.dias_alerta if config else 30

    hoje = date.today()
    limite = hoje + timedelta(days=limite_dias)

    vencidos = Lote.query.filter(Lote.data_validade < hoje).count()
    vencendo = Lote.query.filter(
        Lote.data_validade >= hoje, Lote.data_validade <= limite
    ).count()
    validos = Lote.query.filter(Lote.data_validade > limite).count()

    return {
        "validos": validos,
        "vencendo": vencendo,
        "vencidos": vencidos,
        "dias_alerta": limite_dias,
    }

@app.route("/produto/<int:id_produto>", methods=["PUT"])
@jwt_required()
def editar_produto(id_produto):
    produto = db.session.get(Produto, id_produto)
    if produto is None:
        return "Produto não encontrado", 404

    dados = request.get_json() or {}
    nome = (dados.get("nome_produto") or "").strip()
    codigo_barras = (dados.get("codigo_barras") or "").strip() or None

    if not nome:
        return "Nome obrigatório", 400
    if not codigo_barras:
        return "Código de barras obrigatório", 400
    if not codigo_barras_valido(codigo_barras):
        return "Código de barras inválido", 400
    outro = Produto.query.filter(
        Produto.codigo_barras == codigo_barras,
        Produto.id_produto != id_produto,
    ).first()
    if outro:
        return "Código de barras já cadastrado em outro produto", 409
    if not db.session.get(Categoria, dados.get("id_categoria")):
        return "Categoria não encontrada", 400

    produto.nome_produto = nome
    produto.codigo_barras = codigo_barras
    produto.descricao = dados.get("descricao")
    produto.id_categoria = dados["id_categoria"]
    db.session.commit()
    return "Produto atualizado com sucesso!"

@app.route("/produto/<int:id_produto>", methods=["DELETE"])
@jwt_required()
def excluir_produto(id_produto):
    produto = db.session.get(Produto, id_produto)
    if produto is None:
        return "Produto não encontrado", 404

    try:
        # Os lotes dependem do produto: apaga primeiro, depois o produto
        Lote.query.filter_by(id_produto=id_produto).delete()
        db.session.delete(produto)
        db.session.commit()
    except Exception:
        db.session.rollback()
        return "Não foi possível excluir o produto", 500

    return "Produto excluído com sucesso"

@app.route("/lote/<int:id_lote>", methods=["PUT"])
@jwt_required()
def editar_lote(id_lote):
    lote = Lote.query.get(id_lote)
    if lote is None:
       return "Lote não encontrado", 404
    dados = request.get_json()
    lote.data_validade = dados["data_validade"]
    lote.quantidade = dados["quantidade"]
    lote.id_produto = dados["id_produto"]    
    db.session.commit()
    return "Atualizado com sucesso!"		

@app.route("/lote/<int:id_lote>", methods=["DELETE"])
@jwt_required()
def excluir_lote(id_lote):
    lote = Lote.query.get(id_lote)
    if lote is None:
       return "Lote não encontrado", 404
    db.session.delete(lote)
    db.session.commit()
    return "Lote excluído com sucesso"

@app.route("/relatorio", methods=["GET"])
@jwt_required()
def relatorio():
    status_filtro = request.args.get("status")
    lotes_filtrados = [lote for lote in Lote.query.all() if lote.status() == status_filtro]
    
    totais_por_produto = {}
    for lote in lotes_filtrados:
        nome = lote.produto.nome_produto
        totais_por_produto[nome] = totais_por_produto.get(nome, 0) + lote.quantidade
    
    relatorio_json = [{"nome_produto": nome, "quantidade_total": total} for nome, total in totais_por_produto.items()]
    return relatorio_json

@app.route("/produto_por_codigo/<codigo_barras>", methods=["GET"])
@jwt_required()
def pesquisa_barras(codigo_barras):
    produto = Produto.query.filter_by(codigo_barras=codigo_barras).first()
    if produto is None:
        return "Produto não encontrado", 404
    return produto.to_dict()

@app.route("/")
def rota_principal():
    return "Gestão+ está no ar!"

# ===== Recuperação de senha por e-mail =====

def _agora_utc():
    # Horário UTC sem fuso (combina com a coluna TIMESTAMP do banco)
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _enviar_email(destino, assunto, texto):
    # Configure no ambiente do servidor (nunca no código):
    #   SMTP_HOST, SMTP_PORT (587), SMTP_USER, SMTP_PASSWORD, SMTP_FROM
    # Sem SMTP_HOST, entra em MODO DE TESTE: o e-mail aparece no terminal
    # do Flask em vez de ser enviado (use só em desenvolvimento).
    host = os.getenv("SMTP_HOST")
    if not host:
        print(f"\n[MODO TESTE] E-mail para {destino}\n{assunto}\n{texto}\n")
        return
    try:
        msg = EmailMessage()
        msg["Subject"] = assunto
        msg["From"] = os.getenv("SMTP_FROM") or os.getenv("SMTP_USER")
        msg["To"] = destino
        msg.set_content(texto)
        with smtplib.SMTP(host, int(os.getenv("SMTP_PORT", "587")), timeout=10) as s:
            s.starttls(context=ssl.create_default_context())
            s.login(os.getenv("SMTP_USER"), os.getenv("SMTP_PASSWORD"))
            s.send_message(msg)
    except Exception as erro:
        print("Falha ao enviar e-mail:", erro)


def _cpf_da_requisicao():
    # Chave do limite de tentativas: o CPF informado (além do limite por IP)
    dados = request.get_json(silent=True) or {}
    return re.sub(r"\D", "", dados.get("cpf") or "") or "sem-cpf"


@app.route("/cadastrar_email", methods=["POST"])
@jwt_required()
@limiter.limit("5 per minute")
def cadastrar_email():
    usuario = db.session.get(Usuario, int(get_jwt_identity()))
    if usuario is None:
        return "Usuário não encontrado", 404

    dados = request.get_json(silent=True) or {}
    email = (dados.get("email") or "").strip().lower()

    if not check_password_hash(usuario.senha_hash, dados.get("senha") or ""):
        return "Senha incorreta", 401
    if len(email) > 150 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        return "E-mail inválido", 400

    usuario.email = email
    usuario.email_codigo_hash = None
    usuario.email_codigo_validade = None
    db.session.commit()
    return "E-mail cadastrado com sucesso"


@app.route("/solicitar_codigo_email", methods=["POST"])
@limiter.limit("5 per minute")
@limiter.limit("3 per 15 minutes", key_func=_cpf_da_requisicao)
def solicitar_codigo_email():
    cpf = _cpf_da_requisicao()
    usuario = Usuario.query.filter_by(cpf=cpf).first()

    if usuario is not None and usuario.email:
        agora = _agora_utc()
        recente = (
            usuario.email_codigo_validade is not None
            and usuario.email_codigo_validade - agora > timedelta(minutes=14)
        )
        if not recente:  # não reenvia se um código acabou de ser enviado
            codigo = f"{secrets.randbelow(1_000_000):06d}"
            usuario.email_codigo_hash = generate_password_hash(codigo)
            usuario.email_codigo_validade = agora + timedelta(minutes=15)
            db.session.commit()
            # Em segundo plano: o tempo de resposta não revela se o CPF existe
            threading.Thread(
                target=_enviar_email,
                args=(
                    usuario.email,
                    "Gestão+: código para redefinir a senha",
                    f"Seu código é {codigo}. Ele vale por 15 minutos.\n"
                    "Se você não pediu a redefinição, ignore esta mensagem.",
                ),
            ).start()

    # Mesma resposta exista o CPF, tenha e-mail ou não
    return {"mensagem": "Se o CPF tiver um e-mail cadastrado, enviamos um código."}


@app.route("/redefinir_senha_email", methods=["POST"])
@limiter.limit("5 per minute")
@limiter.limit("5 per 15 minutes", key_func=_cpf_da_requisicao)
def redefinir_senha_email():
    dados = request.get_json(silent=True) or {}
    cpf = _cpf_da_requisicao()
    codigo = re.sub(r"\D", "", dados.get("codigo") or "")
    nova_senha = dados.get("nova_senha") or ""

    if len(codigo) != 6 or not nova_senha:
        return "Preencha CPF, código e nova senha", 400
    if not re.fullmatch(r"(?=.*[a-z])(?=.*\d)[a-z0-9]{8,}", nova_senha):
        return "A senha deve ter ao menos 8 caracteres, com letras minúsculas e números", 400

    usuario = Usuario.query.filter_by(cpf=cpf).first()
    if (
        usuario is None
        or not usuario.email_codigo_hash
        or usuario.email_codigo_validade is None
        or usuario.email_codigo_validade < _agora_utc()
        or not check_password_hash(usuario.email_codigo_hash, codigo)
    ):
        return "CPF ou código inválidos ou expirados", 401

    usuario.senha_hash = generate_password_hash(nova_senha)
    usuario.email_codigo_hash = None  # o código vale uma única vez
    usuario.email_codigo_validade = None
    db.session.commit()
    return "Senha alterada com sucesso"

if __name__ == "__main__":
    modo_debug = os.getenv("FLASK_DEBUG", "0") == "1"
    app.run(debug=modo_debug)