# 06 — Interfaces entre módulos

Contrato interno do pacote `agenda`. Existe para que cinco pessoas possam
escrever código no mesmo dia sem descobrir na hora do merge que cada uma
inventou uma assinatura.

Regra: **assinatura aqui é lei**. Se a implementação precisa de outra forma,
o módulo dono avisa o Arquiteto e este documento muda antes do merge — não
depois.

## 0. Mapa de arquivos e dono

| Arquivo | Dono | Issue |
|---|---|---|
| `agenda/config.py` | Back | INI-9 |
| `agenda/aliases.py` | Back | INI-13 / aliases configuráveis (v1.1) |
| `agenda/errors.py` | Back | INI-9 |
| `agenda/envelope.py` | Back | INI-9 |
| `agenda/router.py` | Back | INI-9 |
| `agenda/server.py` | Back | INI-9 |
| `agenda/__main__.py` | Back | INI-9 |
| `agenda/storage/db.py` | Dados | INI-3 |
| `agenda/storage/migrations/001_inicial.sql` | Dados | INI-3 |
| `agenda/storage/repo.py` | Dados | INI-12 |
| `agenda/tokens.py` | Segurança | INI-5 |
| `agenda/cli/tokens.py` | Segurança | INI-5 |
| `tests/base.py`, `tests/fixtures/` | QA | INI-6 |
| `agenda/ics.py`, `agenda/recurrence.py` | Back | INI-10, INI-16 |
| `agenda/caldav.py` | Back | INI-11 |

Nenhum módulo importa outro por caminho relativo obscuro: sempre
`from agenda.xxx import yyy`.

## 1. `agenda.config`

```python
@dataclass(frozen=True)
class Settings:
    env: str                  # "dev" | "prod"
    host: str                 # padrão "127.0.0.1"
    port: int                 # padrão 8787
    db_path: Path             # ./data/agenda.db
    logs_dir: Path             # logs/
    apple_username: str
    apple_app_password: str   # segredo: nunca em log, nunca em repr
    fuso_padrao: str          # "America/Sao_Paulo"
    janela_max_dias: int      # 90
    allow_delete: bool        # False (AGENDA_ALLOW_DELETE; F6 desligada por padrão)
    log_level: str            # "INFO"
    aliases: dict[str, str]   # alias canônico -> nome exibido; defaults ALIASES_PADRAO
                              # AGENDA_ALIAS_<ALIAS>; vazio/duplicado falha no boot

def load_settings(env_file: Path | None = None) -> Settings: ...
```

`aliases` não muda os nomes canônicos usados em escopos (`pessoal`,
`trabalho`, `faculdade`, `estudos`, `lembretes`): só aponta cada alias para o
nome exibido do calendário/lista no iCloud. `alias_do_calendario(linha,
aliases=None)` aceita o mapa; sem ele vale `ALIASES_PADRAO`.

`Settings.__repr__` deve esconder a senha. Variável ausente ou inválida gera
`ConfigError` no boot, nunca valor silencioso.

## 2. `agenda.errors`

```python
class AppError(Exception):
    status: int          # HTTP
    code: str            # catálogo do 04 §5
    detail: str | None

class ConfigError(Exception): ...
class AppleError(Exception):      # falha ao falar com a Apple
    apple_status: int | None
class ValidationError(AppError):  # 400
class NotFound(AppError):         # 404
class Forbidden(AppError):        # 403
class Unauthorized(AppError):     # 401
class Conflict(AppError):         # 409
class RateLimited(AppError):      # 429
```

Códigos ficam como constantes no mesmo módulo (`APPLE_INDISPONIVEL`,
`JANELA_EXCEDIDA`, `IDEMPOTENCIA_CONFLITANTE`, `IDEMPOTENCIA_EM_VOO`,
`PRECONDICAO_FALHOU`, `PRECONDICAO_NECESSARIA`, `EDICAO_BLOQUEADA`,
`TIPO_CONTEUDO_INVALIDO`, `SERVICO_SOBRECARGA`, `ESCOPO_INSUFICIENTE`, ...).
Nenhum texto de erro inclui corpo cru da Apple.

## 3. `agenda.envelope`

```python
def ok(data: Any, request_id: str, meta: dict | None = None) -> dict: ...
def fail(code: str, message: str, request_id: str, details: dict | None = None) -> dict: ...
def new_request_id() -> str: ...
```

Formato exato do `04-contrato-api.md` §1: `{"ok": true, "data": ..., "meta": ..., "request_id": "..."}`
(`meta` só quando não vazio) e `{"ok": false, "error": {"code": ..., "message": ...}, "request_id": ...}`.

## 4. `agenda.router`

```python
@dataclass(frozen=True)
class RequestContext:
    method: str
    path: str
    query: dict[str, list[str]]
    headers: dict[str, str]
    body: bytes
    request_id: str
    token: TokenInfo | None      # preenchido pelo middleware
    settings: Settings

@dataclass(frozen=True)
class TokenInfo:
    token_id: str
    agente: str
    escopos: tuple[str, ...]     # ex.: ("events:pessoal:read", "audit:read")

Handler = Callable[[RequestContext, dict[str, str]], tuple[int, Any]]

@dataclass(frozen=True)
class Route:
    method: str
    pattern: str                 # "/v1/events/{id}"
    handler: Handler
    scopes: tuple[str, ...]      # vazio = só autenticação

class Router:
    def add(self, method: str, pattern: str, handler: Handler,
            scopes: tuple[str, ...] = ()) -> None: ...
    def match(self, method: str, path: str) -> tuple[Route, dict[str, str]] | None: ...
    def routes(self) -> tuple[Route, ...]: ...
```

Regra dura: rota registrada sem `scopes` explícito só é aceita se estiver no
conjunto `ROTAS_SEM_ESCOPO` (`/v1/health`). Fora disso, `add()` levanta
`ValueError` no boot — é o teste que impede rota nova nascer aberta.

`handler` devolve `(status, payload)`; payload já em forma de `data`, o
envelope é aplicado pelo servidor.

## 5. `agenda.server`

```python
def create_server(settings: Settings, router: Router) -> ThreadingHTTPServer: ...
def build_router(settings: Settings) -> Router: ...
def main() -> int: ...
```

Responsabilidades do servidor: validar `Host`, recusar `Origin`, limite de
corpo, cabeçalhos de resposta, converter `AppError` em envelope de erro,
`request_id` por requisição. Ele **não** contém regra de negócio.

## 6. `agenda.storage.db`

```python
MIGRATIONS_DIR: Path

def connect(db_path: Path) -> sqlite3.Connection:
    """Abre com WAL, foreign_keys=ON, busy_timeout=5000, row_factory=Row."""

def init_db(conn: sqlite3.Connection) -> int:
    """Aplica migrações pendentes e devolve a versão final do schema."""

def current_version(conn: sqlite3.Connection) -> int: ...

def backup(conn: sqlite3.Connection, destino: Path) -> None:
    """Usa Connection.backup(); não existe CLI sqlite3 nesta máquina."""
```

Esquema: `05-dados.md` §3, sem invenção de coluna. Tabelas: `schema_version`,
`shard_cache`, `calendars`, `resources`, `tokens`, `idempotency`, `audit_log`,
`purge_ctx`.

## 7. `agenda.tokens`

```python
PREFIXO = "oaa_v1_"
AGENTE_MAX = 64

def gerar() -> tuple[str, str]:
    """Devolve (token_em_claro, hash_sha256_hex). O claro só existe aqui."""

def hash_token(token: str) -> str: ...

def validar_formato(token: str) -> bool: ...

@dataclass(frozen=True)
class TokenEmitido:
    token_id: str
    token: str          # em claro, mostrado uma vez
    agente: str
    escopos: tuple[str, ...]
    expira_em: str

def emitir(conn, agente: str, escopos: Sequence[str], dias: int = 90,
           operador: bool = False) -> TokenEmitido: ...

def verificar(conn, token: str) -> TokenInfo | None:
    """None para desconhecido, revogado, expirado ou malformado: sem detalhe."""

def listar(conn) -> list[dict]: ...
def revogar(conn, token_id: str) -> bool: ...
```

Escopo no formato `<recurso>:<alias>:<ação>`, com `audit:read` para operador.
Comparação de hash em tempo constante (`hmac.compare_digest`).

`preset(nome, aliases)`, `preset_leitura`, `preset_escrita` e `preset_exclusao`
existem em `agenda.tokens` e expandem presets em escopos concretos; o CLI
`emitir` aceita `--preset leitura|escrita|exclusao` com `--alias <alias>` ou
`--todos`, além de `--escopo`. Não existe `*` armazenado no token.

## 8. `agenda.storage.repo`

Repositórios finos, sem regra de negócio: `CalendarsRepo`, `ResourcesRepo`,
`ShardRepo`, `IdempotencyRepo`, `AuditRepo`. Cada método recebe `conn` como
primeiro argumento. UPSERT sempre pela chave única real: `(calendar_id, href)`
em `resources`, `calendar_id` em `calendars`, `id=1` em `shard_cache`.
**Não** use `(calendar_id, uid)`: mestre e overrides de uma série compartilham
o mesmo `uid` com hrefs diferentes, então `uid` nunca é único (verificado no
SQLite: `ON CONFLICT clause does not match any PRIMARY KEY or UNIQUE constraint`).

## 9. `agenda.ics` (Back, INI-10)

```python
def parse_eventos(raw: bytes, *, fuso: str | tzinfo | None = FUSO_PADRAO) -> list[EventoICS]:
    """Todos os VEVENT do recurso: mestre + overrides. Nunca descarta componente."""

def parse_evento(raw: bytes, *, fuso: str | tzinfo | None = FUSO_PADRAO) -> EventoICS:
    """Atalho para recurso de um VEVENT só: devolve o mestre.
    Recurso com mais de um VEVENT exige `parse_eventos`."""

def gerar_evento(evento: EventoICS, *, fuso: str | tzinfo | None = FUSO_PADRAO,
                 agora: datetime | None = None) -> bytes: ...

def propriedades_do_componente(raw: bytes, *, uid: str,
                               recurrence_id: date | datetime | None = None,
                               nomes: Iterable[str],
                               fuso: str | tzinfo | None = FUSO_PADRAO) -> set[str]: ...

def adicionar_override(raw: bytes, mestre: EventoICS, override: EventoICS, *,
                       fuso: str | tzinfo | None = FUSO_PADRAO,
                       agora: datetime | None = None) -> bytes: ...

def excluir_ocorrencia(raw: bytes, mestre: EventoICS,
                       recurrence_id: date | datetime, *,
                       fuso: str | tzinfo | None = FUSO_PADRAO,
                       agora: datetime | None = None) -> bytes: ...
```

`gerar_evento` sobe `SEQUENCE` e grava `LAST-MODIFIED` quando o conteúdo muda,
preservando os demais VEVENT do recurso (mestre + overrides) e propriedades
desconhecidas. `adicionar_override` cria o VEVENT com `RECURRENCE-ID` sem
tocar no mestre; `excluir_ocorrencia` remove o override daquela ocorrência e
acrescenta `EXDATE` no mestre.

Regra dura: **um recurso CalDAV pode conter vários VEVENT** — o mestre e os
overrides de série, cada um com `RECURRENCE-ID`. Ler só o primeiro componente
descarta a ocorrência alterada e a cancelada, e é o defeito mais caro possível
neste projeto. Quem lê recurso usa `parse_eventos`.

Dia inteiro: `inicio_utc` e `fim_utc` são `date`, não `datetime`, com fim
exclusivo. A rota emite `"2026-03-10"` e `dia_inteiro: true`. Nenhum datetime
sem fuso sai do módulo.

## 10. `tests.base` (QA)

```python
class AgendaTestCase(unittest.TestCase):
    def setUp(self) -> None: ...      # banco em memória migrado, settings de teste
    def tearDown(self) -> None: ...
    def cliente(self, token: str | None = None) -> "ClienteHTTP": ...

class ClienteHTTP:
    def get(self, path: str, **kw) -> Response: ...
    def post(self, path: str, json: dict | None = None, **kw) -> Response: ...
```

Fixtures `.ics` em `tests/fixtures/` com nome descritivo
(`serie_semanal_com_exdate.ics`), e um `tests/fixtures/README.md` dizendo o
que cada uma prova.

## 11. Definição de pronto (resumo operacional)

Uma issue só muda para `Done` quando: teste passa, `pytest` inteiro verde,
Revisor aprovou o diff, e o critério de aceite da issue tem evidência. Sem
isso, ela fica em `In Review` e o motivo vai no comentário.
