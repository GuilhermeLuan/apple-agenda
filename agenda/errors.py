"""Catálogo central de erros (04-contrato-api.md §5) e exceções do serviço."""

from __future__ import annotations

# --- códigos do catálogo -------------------------------------------------
REQUISICAO_INVALIDA = "REQUISICAO_INVALIDA"
PARAMETROS_OBRIGATORIOS = "PARAMETROS_OBRIGATORIOS"
JANELA_EXCEDIDA = "JANELA_EXCEDIDA"
CONFIRMACAO_OBRIGATORIA = "CONFIRMACAO_OBRIGATORIA"
IDEMPOTENCY_KEY_AUSENTE = "IDEMPOTENCY_KEY_AUSENTE"
VALIDACAO_FALHOU = "VALIDACAO_FALHOU"
TOKEN_AUSENTE = "TOKEN_AUSENTE"
TOKEN_INVALIDO = "TOKEN_INVALIDO"
ESCOPO_INSUFICIENTE = "ESCOPO_INSUFICIENTE"
ROTA_NAO_ENCONTRADA = "ROTA_NAO_ENCONTRADA"
EVENTO_NAO_ENCONTRADO = "EVENTO_NAO_ENCONTRADO"
LEMBRETE_NAO_ENCONTRADO = "LEMBRETE_NAO_ENCONTRADO"
CALENDARIO_NAO_ENCONTRADO = "CALENDARIO_NAO_ENCONTRADO"
ESCOPO_OCORRENCIA_OBRIGATORIO = "ESCOPO_OCORRENCIA_OBRIGATORIO"
PRECONDICAO_FALHOU = "PRECONDICAO_FALHOU"
PRECONDICAO_NECESSARIA = "PRECONDICAO_NECESSARIA"
EDICAO_BLOQUEADA = "EDICAO_BLOQUEADA"
TIPO_CONTEUDO_INVALIDO = "TIPO_CONTEUDO_INVALIDO"
CABECALHOS_EXCEDIDOS = "CABECALHOS_EXCEDIDOS"
SERVICO_SOBRECARGA = "SERVICO_SOBRECARGA"
IDEMPOTENCIA_CONFLITANTE = "IDEMPOTENCIA_CONFLITANTE"
PAYLOAD_EXCEDIDO = "PAYLOAD_EXCEDIDO"
FUSO_INVALIDO = "FUSO_INVALIDO"
RRULE_NAO_SUPORTADA = "RRULE_NAO_SUPORTADA"
RECORRENCIA_NAO_SUPORTADA = "RECORRENCIA_NAO_SUPORTADA"
RESULTADO_MUITO_GRANDE = "RESULTADO_MUITO_GRANDE"
LIMITE_REQUISICOES = "LIMITE_REQUISICOES"
ERRO_INTERNO = "ERRO_INTERNO"
APPLE_INDISPONIVEL = "APPLE_INDISPONIVEL"
CREDENCIAL_APPLE_INVALIDA = "CREDENCIAL_APPLE_INVALIDA"
BANCO_INDISPONIVEL = "BANCO_INDISPONIVEL"
CONFIRMACAO_PENDENTE = "CONFIRMACAO_PENDENTE"

# Alias interno: ETag vencido é 412 PRECONDICAO_FALHOU (04 §5). CONFLITO_VERSAO
# foi removido do contrato e não deve ser emitido.
ETAG_DESATUALIZADO = PRECONDICAO_FALHOU
IDEMPOTENCIA_EM_VOO = "IDEMPOTENCIA_EM_VOO"

# Códigos de infraestrutura HTTP exigidos pelo servidor (Host, Origin, método,
# 421/405). O §5 não os lista, mas as respostas precisam de código estável.
HOST_INVALIDO = "HOST_INVALIDO"
ORIGEM_PROIBIDA = "ORIGEM_PROIBIDA"
METODO_NAO_PERMITIDO = "METODO_NAO_PERMITIDO"

# --- catálogo: código -> (status HTTP, mensagem pt-BR) --------------------
CATALOGO: dict[str, tuple[int, str]] = {
    REQUISICAO_INVALIDA: (400, "A requisição não pôde ser lida. Verifique o JSON e os parâmetros."),
    PARAMETROS_OBRIGATORIOS: (400, "Informe os campos obrigatórios: {campos}."),
    JANELA_EXCEDIDA: (400, "O período máximo por consulta é de 90 dias."),
    CONFIRMACAO_OBRIGATORIA: (400, "Para apagar, envie confirm_uid com o UID do evento. A exclusão é definitiva."),
    IDEMPOTENCY_KEY_AUSENTE: (400, "Envie o header Idempotency-Key para criar com segurança."),
    VALIDACAO_FALHOU: (400, "Um ou mais campos são inválidos."),
    TOKEN_AUSENTE: (401, "Token de acesso ausente."),
    TOKEN_INVALIDO: (401, "Token de acesso inválido ou revogado."),
    ESCOPO_INSUFICIENTE: (403, "Este token não tem o escopo necessário para a operação."),
    ROTA_NAO_ENCONTRADA: (404, "Rota não encontrada."),
    EVENTO_NAO_ENCONTRADO: (404, "Evento não encontrado."),
    LEMBRETE_NAO_ENCONTRADO: (404, "Lembrete não encontrado."),
    CALENDARIO_NAO_ENCONTRADO: (404, "Calendário ou lista não encontrado."),
    ESCOPO_OCORRENCIA_OBRIGATORIO: (
        409,
        "Este evento é recorrente. Informe scope=occurrence ou scope=series.",
    ),
    PRECONDICAO_FALHOU: (412, "O recurso mudou ou o identificador já existe; leia de novo."),
    PRECONDICAO_NECESSARIA: (428, "Envie If-Match com a revision lida."),
    EDICAO_BLOQUEADA: (409, "Este evento não pode ser alterado com segurança: {motivo}."),
    TIPO_CONTEUDO_INVALIDO: (415, "Envie Content-Type: application/json."),
    CABECALHOS_EXCEDIDOS: (431, "Mais de 8 KiB ou 50 cabeçalhos."),
    SERVICO_SOBRECARGA: (503, "Serviço sobrecarregado; tente em alguns segundos."),
    IDEMPOTENCIA_CONFLITANTE: (
        409,
        "A mesma Idempotency-Key foi usada com um corpo diferente.",
    ),
    IDEMPOTENCIA_EM_VOO: (409, "A mesma Idempotency-Key já está em processamento. Aguarde a primeira terminar."),
    PAYLOAD_EXCEDIDO: (413, "O corpo da requisição passa de 64 KB."),
    FUSO_INVALIDO: (422, "Fuso inválido. Use um nome IANA, como America/Sao_Paulo."),
    RRULE_NAO_SUPORTADA: (
        422,
        "A regra de recorrência usa um recurso não suportado nesta versão.",
    ),
    RECORRENCIA_NAO_SUPORTADA: (
        422,
        "Esta forma de recorrência não é suportada nesta versão.",
    ),
    RESULTADO_MUITO_GRANDE: (
        422,
        "A consulta gera mais de 1.000 ocorrências. Reduza o período.",
    ),
    LIMITE_REQUISICOES: (429, "Muitas requisições em pouco tempo. Aguarde e tente de novo."),
    ERRO_INTERNO: (
        500,
        "Erro interno. Tente de novo e informe o request_id se persistir.",
    ),
    APPLE_INDISPONIVEL: (
        503,
        "O calendário da Apple está indisponível; nada foi alterado.",
    ),
    CREDENCIAL_APPLE_INVALIDA: (
        503,
        "A credencial da Apple foi recusada. O operador precisa atualizar a senha de app.",
    ),
    BANCO_INDISPONIVEL: (503, "O banco local está indisponível. Tente de novo."),
    CONFIRMACAO_PENDENTE: (
        503,
        "A escrita pode ter sido aplicada. Consulte o id ou o uid antes de repetir.",
    ),
    HOST_INVALIDO: (421, "Host não permitido. Use 127.0.0.1 ou localhost."),
    ORIGEM_PROIBIDA: (403, "Requisições com Origin não são aceitas."),
    METODO_NAO_PERMITIDO: (405, "Método não permitido para esta rota."),
}


def status_de(code: str) -> int:
    """Status HTTP de um código do catálogo."""
    return CATALOGO[code][0]


def mensagem(code: str, **campos: object) -> str:
    """Mensagem pt-BR do catálogo, formatada com os campos conhecidos."""
    texto = CATALOGO[code][1]
    if campos and "{" in texto:
        try:
            return texto.format(**campos)
        except KeyError:
            return texto
    return texto


# --- exceções ------------------------------------------------------------
class ConfigError(Exception):
    """Configuração ausente ou inválida. Aborta o boot."""


class AppleError(Exception):
    """Falha ao falar com a Apple. Nunca carrega corpo cru da Apple."""

    apple_status: int | None = None


class AppError(Exception):
    """Erro de aplicação com status e código do catálogo."""

    status: int = 500
    code: str = ERRO_INTERNO

    def __init__(
        self,
        code: str | None = None,
        detail: str | None = None,
        *,
        details: dict | None = None,
        message: str | None = None,
    ) -> None:
        if code is not None:
            self.code = code
        if self.code in CATALOGO:
            self.status = CATALOGO[self.code][0]
        self.detail = detail
        self.details = details
        self.headers: dict[str, str] = {}
        self.message = message or mensagem(self.code, **(details or {}))
        super().__init__(self.message)


class ValidationError(AppError):
    status = 400
    code = VALIDACAO_FALHOU


class NotFound(AppError):
    status = 404
    code = ROTA_NAO_ENCONTRADA


class Forbidden(AppError):
    status = 403
    code = ESCOPO_INSUFICIENTE


class Unauthorized(AppError):
    status = 401
    code = TOKEN_INVALIDO


class Conflict(AppError):
    status = 412
    code = PRECONDICAO_FALHOU


class PrecondicaoNecessaria(AppError):
    status = 428
    code = PRECONDICAO_NECESSARIA


class EdicaoBloqueada(AppError):
    status = 409
    code = EDICAO_BLOQUEADA

    def __init__(self, motivo: str = "serie", **kwargs) -> None:
        kwargs.setdefault("details", {"motivo": motivo})
        super().__init__(**kwargs)

    @property
    def motivo(self) -> str:
        return str((self.details or {}).get("motivo") or "serie")


class TipoConteudoInvalido(AppError):
    status = 415
    code = TIPO_CONTEUDO_INVALIDO


class RateLimited(AppError):
    status = 429
    code = LIMITE_REQUISICOES


# Exceções de infraestrutura do servidor ---------------------------------
class HostInvalido(AppError):
    status = 421
    code = HOST_INVALIDO


class OrigemProibida(Forbidden):
    code = ORIGEM_PROIBIDA


class MetodoNaoPermitido(AppError):
    status = 405
    code = METODO_NAO_PERMITIDO


class PayloadExcedido(AppError):
    status = 413
    code = PAYLOAD_EXCEDIDO


class CabecalhosExcedidos(AppError):
    status = 431
    code = CABECALHOS_EXCEDIDOS
