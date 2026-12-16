# Stage 1: Build do Frontend React + Vite + TypeScript
FROM node:22-slim AS frontend-builder

WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json* ./
RUN npm ci --no-audit --no-fund || npm install --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# Stage 2: Runtime Python + Chrome Headless + FastAPI + SPA
FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
ENV PYTHONUNBUFFERED=1
ENV TZ=America/Sao_Paulo
ENV FRONTEND_DIST_DIR=/opt/frontend_dist

# Instala ferramentas e Google Chrome com resolução automática de dependências
RUN apt-get update && apt-get install -y --no-install-recommends \
    tzdata \
    wget \
    curl \
    gnupg \
    ca-certificates \
    fonts-liberation \
    && ln -fs /usr/share/zoneinfo/America/Sao_Paulo /etc/localtime \
    && dpkg-reconfigure -f noninteractive tzdata \
    && wget -q https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb \
    && apt-get install -y --no-install-recommends ./google-chrome-stable_current_amd64.deb \
    && rm -f google-chrome-stable_current_amd64.deb \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Instala dependências do Python
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copia o build do frontend fora de /app (preservado mesmo com bind mount .:/app)
COPY --from=frontend-builder /frontend/dist /opt/frontend_dist

# Copia o código da aplicação
COPY . .

# Garante diretórios necessários
RUN mkdir -p downloads output logs

# Padrão: executa a extração para D-1
CMD ["python", "main.py"]
