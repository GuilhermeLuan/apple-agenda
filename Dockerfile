# syntax=docker/dockerfile:1
# Imagem da API de agenda e lembretes da Apple (03-arquitetura.md, seções 3 e 6).
# Python 3.12 porque é a versão da stack e a mesma do servidor.

FROM python:3.12-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TZ=America/Sao_Paulo \
    PATH="/opt/venv/bin:$PATH"

# tzdata do sistema: zoneinfo precisa dos fusos históricos (03 §5.5)
RUN apt-get update \
 && apt-get install -y --no-install-recommends tzdata ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# usuário sem privilégio, uid fixo para casar com o dono de ./data e ./logs no host
RUN groupadd --gid 10001 agenda \
 && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin agenda

WORKDIR /app

# dependências antes do código, para aproveitar cache de camada no CI
COPY requirements.txt ./
RUN python -m venv /opt/venv \
 && pip install --no-cache-dir -r requirements.txt

# o contexto já vem filtrado pelo .dockerignore (docs, .git, dados e logs ficam fora)
COPY --chown=10001:10001 . .

USER 10001:10001
EXPOSE 8787

# a API escuta só em loopback e recebe a senha da Apple por env_file, nunca por argumento
CMD ["python", "-m", "agenda"]
