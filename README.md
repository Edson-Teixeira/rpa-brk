# Plataforma de RPA & Auditoria de Operações em Campo

Sistema de automação (RPA), persistência em banco de dados e painel web de monitoramento, auditoria e controle de Boletim de Medição (BM) para contratos de serviços em campo integrados a um portal corporativo de gestão de ordens de serviço (Field Service).

---

## Visão Geral

O projeto automatiza o ciclo completo de coleta, enriquecimento, validação e auditoria de Ordens de Serviço (OS) distribuídas entre diferentes frentes operacionais:

- **Fiscalização:** extração diária de atividades, preenchimento automático de habilidades faltantes, classificação de serviços e precificação via tabela de valores no banco.
- **Hidrômetro (Hidrometria):** exportação diária de OS, enriquecimento de atividades sem habilidade apontada e consolidação financeira.
- **Pavimento Comercial:** exportação de recomposições, coleta automática de metragem nos detalhes de cada OS concluída, captura de print de evidência para conferência, detecção de anomalias e revisão protegida contra sobrescrita.
- **Pavimento Operacional:** estrutura preparada para consolidação, auditoria de OS/BM e acompanhamento por equipe e período.

---

## Como o Projeto Funciona

### 1. Pipeline de Extração (RPA)
O robô (`main.py`) executa as etapas abaixo de forma sequencial e resiliente:

1. **Autenticação Segura:** acessa o portal de campo via Selenium (Chrome ou Firefox em modo headless), realiza login e trata automaticamente conflitos de sessão ativa.
2. **Seleção de Data e Base:** navega no calendário do console até a data alvo (`hoje`, `ontem` ou data específica) e seleciona a base/árvore de recursos correspondente ao módulo.
3. **Exportação e Enriquecimento:** baixa o CSV base de atividades e, quando necessário, abre individualmente as OS concluídas para extrair campos que não constam no CSV (como habilidades compostas e metragem apontada pelo técnico, além de capturar prints temporários de auditoria).
4. **Persistência Idempotente (PostgreSQL):** atualiza apenas os registros da data processada, **preservando intactas** as OS já validadas manualmente (`validado = TRUE`) e aplicando revisões protegidas.
5. **Auditoria de Execução e Encerramento:** grava métricas da execução (duração, linhas coletadas, correções e status) no histórico do banco e executa logout formal para liberar a sessão no portal.

### 2. Agendamento Automático
Tanto o servidor web integrado (`api_server.py`) quanto o agendador dedicado (`scheduler.py`) suportam rotinas automáticas no fuso horário de Brasília (`America/Sao_Paulo`):

- **Coletas Parciais:** de `09:00` às `18:00` (a cada 1 hora) — atualiza os dados do dia corrente (`hoje`).
- **Coleta Definitiva:** às `01:00` — consolida o fechamento do dia anterior (`ontem`).

### 3. Painel Web, Auditoria & BM por Contrato
O painel web é servido por **FastAPI + Uvicorn (`api_server.py`)** com interface em **React + Vite + TypeScript + Tailwind CSS (`frontend/`)**, com alternância instantânea entre **Modo Light (ERP Moderno)** e **Modo Dark (Command Center)**:

- **Dashboard Administrativo (`/`):**
  - Visão do próximo e último disparo, status em tempo real, volume consolidado no banco, histórico de execuções e visualizador de logs ao vivo.
  - Disparo manual sob demanda (por data e módulo).
  - Barra de acesso rápido às páginas de auditoria de cada contrato.
  - Gestão completa de usuários, cargos e permissões por contrato.
- **Páginas Dedicadas de Auditoria e BM:**
  - **Fiscalização (`/auditoria-fiscalizacao`)**
  - **Hidrômetro (`/auditoria-hidrometro`)**
  - **Pavimento Operacional (`/auditoria-pavimento-operacional`)**
  - **Pavimento Comercial (`/auditoria-pavimento`)**
- **Recursos das Telas de Auditoria:**
  - KPIs de OS totais, **Concluídas**, **Não Concluídas** (com detalhamento de canceladas, suspensas e pendentes), taxa de conclusão e **valor consolidado de BM**.
  - Agrupamento temporal por **Dia**, **Semana** e **Ciclo de Medição (dia 16 ao dia 15 do mês seguinte)**, com atalhos rápidos de período.
  - Visão consolidada **por Equipe** (com drill-down por dia/semana/ciclo e OS da equipe).
  - **Resumo BM por Serviço/Habilidade** e listagem paginada de OS com filtros avançados e exportação em CSV (compatível com Excel PT-BR).
  - Na auditoria de **Pavimento Comercial**: detecção automática de metragens fora do padrão, conferência por print, aprovação/correção protegida contra sobrescrita e importação de planilhas (`.xlsx`/`.csv`) com validação inteligente de datas.

### 4. Autenticação e Controle de Acesso (RBAC Multi-Contrato)
Gerenciado por `src/web_auth.py`:

- Senhas armazenadas com hash seguro **PBKDF2-HMAC-SHA256** (com salt aleatório por usuário).
- Sessões via cookie `HttpOnly` (`SameSite=Lax`) assinadas com **HMAC-SHA256**.
- Dois perfis de acesso:
  - **`admin`:** acesso irrestrito ao painel de controle, disparo do RPA, logs, gestão de usuários e todas as páginas de auditoria.
  - **`analista`:** acesso restrito exclusivamente aos contratos habilitados na **flag multi-contrato** do usuário (um analista pode ter permissão em 1 ou mais contratos simultaneamente: *Fiscalização*, *Hidrômetro*, *Pavimento Operacional* e/ou *Pavimento Comercial*).

---

## Estrutura do Projeto

```text
.
├── main.py                        # Orquestrador CLI da pipeline RPA
├── scheduler.py                   # Agendador standalone (parciais 09h-18h e definitiva 01h)
├── api_server.py                  # Servidor Web oficial (FastAPI + Uvicorn + SPA + Agendador)
├── web_server.py                  # Servidor Web legado (mantido como fallback)
├── frontend/                      # SPA React + Vite + TypeScript (Modo Light 05 / Dark 04)
├── Dockerfile                     # Imagem multi-stage (Node 22 + Python 3.12 + Chrome headless)
├── docker-compose.yml             # Orquestração dos serviços dashboard e worker
├── requirements.txt               # Dependências Python
├── .env.example                   # Modelo de variáveis de ambiente (sem credenciais reais)
└── src/
    ├── config.py                  # Carregamento de variáveis de ambiente, diretórios e fuso BRT
    ├── browser.py                 # Inicialização do WebDriver (Chrome/Firefox) e controle de zoom
    ├── auth.py                    # Autenticação, tratamento de sessão e logout no portal de campo
    ├── database.py                # Persistência PostgreSQL, regras de negócio, revisões e auditoria
    ├── web_auth.py                # Usuários, hash de senha, sessões HMAC e controle multi-contrato
    ├── auditoria_contratos.py     # Consultas analíticas e exportação CSV das auditorias por contrato
    ├── contrato_bases.py          # Importação/Exportação unificada (XLSX/CSV) para todos os contratos
    ├── pavimento_importer.py      # Importador de planilhas (.xlsx/.csv) com proteção de validados
    └── modules/
        ├── fiscalizacao.py        # Navegação, filtro de data e exportação de Fiscalização
        ├── hidrometria.py         # Exportação e enriquecimento de habilidades de Hidrometria
        └── pavimento_comercial.py # Extração de metragem e captura de prints de Pavimento Comercial
```

---

## Configuração

1. Copie o arquivo de exemplo de variáveis de ambiente para `.env` (este arquivo é ignorado pelo Git e **nunca** deve ser versionado):

```bash
cp .env.example .env
```

2. Preencha o arquivo `.env` com os dados do seu ambiente:

```env
# Portal de Gestão de Operações em Campo
PORTAL_URL=https://seu-portal.exemplo.com/
PORTAL_USER=<seu_usuario_do_portal>
PORTAL_PASSWORD=<sua_senha_do_portal>

# Navegador (chrome ou firefox)
BROWSER_TYPE=chrome
HEADLESS=true
BROWSER_ZOOM=50

# Diretórios locais
DOWNLOAD_DIR=downloads
OUTPUT_DIR=output
TEMPLATE_DIR=templates

# Banco de Dados PostgreSQL
DB_HOST=<endereco_do_banco>
DB_PORT=5432
DB_USER=<usuario_do_banco>
DB_PASSWORD=<senha_do_banco>
DB_NAME=<nome_do_banco>

# Autenticação do Painel Web
AUTH_SECRET_KEY=<chave_aleatoria_forte>
AUTH_ADMIN_USER=<usuario_admin_inicial>
AUTH_ADMIN_PASSWORD=<senha_admin_inicial>
AUTH_ANALISTA_USER=<usuario_analista_inicial>
AUTH_ANALISTA_PASSWORD=<senha_analista_inicial>
```

> **Nota:** verifique em `src/config.py` os nomes exatos das variáveis esperadas pelo seu arquivo `.env` local. Nunca versione credenciais, tokens, chaves secretas ou endereços internos no repositório.

---

## Execução

### Via Docker Compose (Recomendado)

```bash
# Construir e subir o painel web + agendador em segundo plano
docker compose up -d --build
```

O painel ficará disponível na porta configurada em `PORT` (padrão: `http://localhost:8090`).

### Execução Local (Python)

```bash
# Instalar dependências
pip install -r requirements.txt

# Compilar o frontend React (se ainda não compilado)
cd frontend && npm install && npm run build && cd ..

# Iniciar o painel web + agendador integrado (porta padrão 8090)
python3 api_server.py

# Executar a pipeline RPA manualmente para D-1 (ontem)
python3 main.py

# Executar para uma data e módulo específicos
python3 main.py --data hoje --modulo fiscalizacao
python3 main.py --data 15/11/2026 --modulo hidrometria
python3 main.py --data ontem --modulo pavimento_comercial
```

---

## Boas Práticas de Segurança

- Mantenha `.env`, `downloads/`, `output/` e `logs/` sempre no `.gitignore`.
- Defina uma `AUTH_SECRET_KEY` forte e exclusiva em produção.
- Altere as senhas iniciais imediatamente após o primeiro login no painel administrativo.
- Atribua a cada usuário analista apenas os contratos estritamente necessários à sua operação.
