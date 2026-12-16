# Robô de Atendimento IA

Microsserviço FastAPI que responde clientes com base no catálogo real do
restaurante, buscado no núcleo (`app-appetito-backend`) pelo slug. A IA é
o Groq (`llama-3.3-70b-versatile` via LangChain). Quem chama é o núcleo,
nos webhooks em modo interativo; o link do cardápio é anexado de forma
determinística quando o cliente pede cardápio, pedido ou link.

## Configuração

Copie `.env.example` para `.env` e preencha:

- `GROQ_API_KEY`: IA real. Sem ela, modo simulação sinalizado.
- `ROBO_API_KEY`: chave interna compartilhada com o núcleo. Obrigatória;
  sem ela, `/robo/chat` responde 503, e sem o header
  `X-Internal-Api-Key` correto, 401.
- `BACKEND_API_URL`: núcleo de onde vem o catálogo.
- `MENU_BASE_URL`: base do link `{MENU_BASE_URL}/{slug}`.
- `ALLOWED_ORIGINS`: origens permitidas no CORS, separadas por vírgula.
- `APP_ENV`: `development` (padrão) ou `production`. Em produção, origem
  curinga (`*`) no CORS é ignorada.
- `LOG_LEVEL`: nível dos logs estruturados em JSON no stdout (`DEBUG`,
  `INFO` padrão, `WARNING`, `ERROR`, `CRITICAL`).
- `PORT`: porta do servidor (padrão `8002`).

Nenhum valor real de credencial vai para o repositório, README ou log.

## Rodar

```bash
docker compose up --build
# ou, sem Docker:
pip install -r requirements.txt
uvicorn main:app --port 8002
```

Saúde: `GET http://localhost:8002/health` (público, sem autenticação,
responde apenas `{"status":"healthy","service":"robo_ia_atendimento"}`).
Conversa: `POST http://localhost:8002/robo/chat` com o header interno e
`{session_id, message, restaurant_name, slug, source}`.

## Docker e produção

- A imagem roda como usuário não-root (`app`), sem `--reload` e com
  `HEALTHCHECK` em `GET /health`.
- Os logs saem em JSON estruturado no stdout (`ts`, `level`, `logger`,
  `message`, `exception`), sem segredos nem payloads.
- `docker compose up -d --build` sobe o serviço com `restart: unless-stopped`.

## Testes

```bash
pip install pytest httpx
python -m pytest test/ -q
```
