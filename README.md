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

## Rodar

```bash
docker compose up --build
# ou, sem Docker:
pip install -r requirements.txt
uvicorn main:app --port 8002
```

Saúde: `GET http://localhost:8002/health`.
Conversa: `POST http://localhost:8002/robo/chat` com o header interno e
`{session_id, message, restaurant_name, slug, source}`.

## Testes

```bash
pip install pytest httpx
python -m pytest test/ -q
```
