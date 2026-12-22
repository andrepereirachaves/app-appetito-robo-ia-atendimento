import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["ROBO_API_KEY"] = "chave-interna-de-teste"
os.environ["GROQ_API_KEY"] = "groq-de-teste"
os.environ["MENU_BASE_URL"] = "http://localhost:3001"

import pytest
from fastapi.testclient import TestClient

import router as robo
from main import app

client = TestClient(app)
HEADERS = {"X-Internal-Api-Key": "chave-interna-de-teste"}
CATALOG = {
    "restaurant": {"name": "Teste Burger", "slug": "teste-burger",
                   "delivery_info": {"delivery_fee": 5, "min_order": 20,
                                     "delivery_time": "40 min", "working_hours": "18h-23h"}},
    "categories": [{"id": 1, "name": "Lanches"}],
    "products": [{"name": "X-Burger", "category_id": 1, "price": 25.0,
                  "promotional_price": 19.9, "sizes": []}],
}
BODY = {"session_id": "s1", "message": "oi", "restaurant_name": "Teste Burger",
        "slug": "teste-burger", "source": "whatsapp"}


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    robo._reset_state()
    async def fake_catalog(slug):
        return CATALOG
    monkeypatch.setattr(robo, "_fetch_catalog", fake_catalog)
    yield


def test_sem_chave_interna_401():
    assert client.post("/robo/chat", json=BODY).status_code == 401
    r = client.post("/robo/chat", json=BODY, headers={"X-Internal-Api-Key": "errada"})
    assert r.status_code == 401


def test_sem_robo_api_key_503(monkeypatch):
    monkeypatch.delenv("ROBO_API_KEY")
    assert client.post("/robo/chat", json=BODY, headers=HEADERS).status_code == 503


def test_contexto_com_preco_entra_no_prompt(monkeypatch):
    captured = {}
    def fake_llm(prompt, history, message):
        captured["prompt"] = prompt
        return "Temos X-Burger."
    monkeypatch.setattr(robo, "_call_llm", fake_llm)
    r = client.post("/robo/chat", json={**BODY, "message": "quanto custa o x-burger?"}, headers=HEADERS)
    assert r.status_code == 200
    assert "X-Burger" in captured["prompt"]
    assert "R$ 19,90" in captured["prompt"]
    assert "Nunca invente" in captured["prompt"]


def test_link_anexado_quando_pede_cardapio(monkeypatch):
    monkeypatch.setattr(robo, "_call_llm", lambda p, h, m: "Claro!")
    r = client.post("/robo/chat", json={**BODY, "message": "manda o cardápio"}, headers=HEADERS)
    assert "http://localhost:3001/teste-burger" in r.json()["response"]


def test_link_nao_duplica(monkeypatch):
    monkeypatch.setattr(robo, "_call_llm",
                        lambda p, h, m: "Aqui: http://localhost:3001/teste-burger")
    r = client.post("/robo/chat", json={**BODY, "message": "quero fazer um pedido"}, headers=HEADERS)
    assert r.json()["response"].count("http://localhost:3001/teste-burger") == 1


def test_catalogo_fora_do_ar_sem_link_sem_pedido(monkeypatch):
    async def down(slug):
        return None
    monkeypatch.setattr(robo, "_fetch_catalog", down)
    r = client.post("/robo/chat", json=BODY, headers=HEADERS)
    assert r.status_code == 200
    assert r.json()["intent"] == "catalog_unavailable"
    assert "http://localhost:3001/teste-burger" not in r.json()["response"]
    r2 = client.post("/robo/chat", json={**BODY, "message": "manda o cardápio"}, headers=HEADERS)
    assert "http://localhost:3001/teste-burger" in r2.json()["response"]


def test_historico_entra_na_segunda_mensagem(monkeypatch):
    seen = []
    def fake_llm(prompt, history, message):
        seen.append(list(history))
        return "ok"
    monkeypatch.setattr(robo, "_call_llm", fake_llm)
    client.post("/robo/chat", json={**BODY, "message": "primeira"}, headers=HEADERS)
    client.post("/robo/chat", json={**BODY, "message": "segunda"}, headers=HEADERS)
    assert seen[0] == []
    assert ("cliente", "primeira") in seen[1]


def test_mensagem_longa_422():
    r = client.post("/robo/chat", json={**BODY, "message": "a" * 1001}, headers=HEADERS)
    assert r.status_code == 422


def test_rate_limit_429(monkeypatch):
    monkeypatch.setattr(robo, "_call_llm", lambda p, h, m: "ok")
    for _ in range(robo.RATE_LIMIT_MESSAGES):
        assert client.post("/robo/chat", json=BODY, headers=HEADERS).status_code == 200
    assert client.post("/robo/chat", json=BODY, headers=HEADERS).status_code == 429


def test_mock_sinalizado_com_link(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY")
    r = client.post("/robo/chat", json={**BODY, "message": "manda o link"}, headers=HEADERS)
    assert r.json()["intent"] == "mock_fallback"
    assert "http://localhost:3001/teste-burger" in r.json()["response"]


def test_taxa_de_entrega_nao_anexa_link(monkeypatch):
    monkeypatch.setattr(robo, "_call_llm", lambda p, h, m: "A taxa é R$ 5,00.")
    r = client.post("/robo/chat", json={**BODY, "message": "qual a taxa de entrega?"}, headers=HEADERS)
    assert "http://localhost:3001" not in r.json()["response"]


def test_preco_inventado_e_bloqueado(monkeypatch):
    monkeypatch.setattr(robo, "_call_llm",
                        lambda p, h, m: "Temos pizza grande por R$ 49,90!")
    r = client.post("/robo/chat", json={**BODY, "message": "tem pizza?"}, headers=HEADERS)
    assert r.json()["intent"] == "unvalidated_reply_blocked"
    assert "49,90" not in r.json()["response"]
    assert "pizza" not in r.json()["response"].lower()


def test_preco_real_do_catalogo_passa(monkeypatch):
    monkeypatch.setattr(robo, "_call_llm",
                        lambda p, h, m: "O X-Burger está R$ 19,90 na promoção.")
    r = client.post("/robo/chat", json={**BODY, "message": "quanto custa?"}, headers=HEADERS)
    assert r.json()["intent"] == "general_query"
    assert "R$ 19,90" in r.json()["response"]


def test_link_estranho_e_bloqueado(monkeypatch):
    monkeypatch.setattr(robo, "_call_llm",
                        lambda p, h, m: "Pede aqui: https://exemplo-malicioso.com/x")
    r = client.post("/robo/chat", json={**BODY, "message": "oi"}, headers=HEADERS)
    assert r.json()["intent"] == "unvalidated_reply_blocked"
    assert "exemplo-malicioso" not in r.json()["response"]


def test_historico_nao_vaza_entre_restaurantes(monkeypatch):
    seen = []
    def fake_llm(prompt, history, message):
        seen.append(list(history))
        return "ok"
    monkeypatch.setattr(robo, "_call_llm", fake_llm)
    client.post("/robo/chat", json={**BODY, "message": "segredo da loja A"}, headers=HEADERS)
    client.post("/robo/chat", json={**BODY, "message": "oi", "slug": "outra-loja",
                                    "restaurant_name": "Outra Loja"}, headers=HEADERS)
    assert seen[1] == []
    client.post("/robo/chat", json={**BODY, "message": "de novo"}, headers=HEADERS)
    assert ("cliente", "segredo da loja A") in seen[2]


# --- BDD 22/12/2026: R4 validação de saída, R5 link só quando pedido,
# --- R6 pedido guiado ao cardápio, R9 sessão por restaurante.

def _chat(message, **extra):
    return client.post("/robo/chat", json={**BODY, "message": message, **extra},
                       headers=HEADERS)


def test_r4_produto_inventado_sem_preco_e_bloqueado(monkeypatch):
    monkeypatch.setattr(robo, "_call_llm",
                        lambda p, h, m: "Temos pizza de calabresa, é uma delícia!")
    r = _chat("tem pizza?")
    assert r.json()["intent"] == "unvalidated_reply_blocked"
    assert "pizza" not in r.json()["response"].lower()


def test_r4_produto_inventado_com_preco_igual_ao_catalogo_e_bloqueado(monkeypatch):
    # R$ 19,90 existe (promoção do X-Burger), mas pizza não existe na loja.
    monkeypatch.setattr(robo, "_call_llm",
                        lambda p, h, m: "A pizza grande sai por R$ 19,90.")
    r = _chat("quanto custa a pizza?")
    assert r.json()["intent"] == "unvalidated_reply_blocked"
    assert "19,90" not in r.json()["response"]


def test_r4_preco_inventado_em_outros_formatos_e_bloqueado(monkeypatch):
    for reply in ("Sai por R$ 49.", "Sai por 49,90.", "Sai por 49 reais."):
        monkeypatch.setattr(robo, "_call_llm", lambda p, h, m, r=reply: r)
        r = _chat("quanto custa?")
        assert r.json()["intent"] == "unvalidated_reply_blocked", reply
        assert "49" not in r.json()["response"]


def test_r4_confirmacao_de_item_inexistente_e_bloqueada(monkeypatch):
    monkeypatch.setattr(robo, "_call_llm", lambda p, h, m: "Temos sim, pode pedir!")
    r = _chat("vocês têm sushi?")
    assert r.json()["intent"] == "unvalidated_reply_blocked"


def test_r4_negacao_honesta_passa(monkeypatch):
    monkeypatch.setattr(
        robo, "_call_llm",
        lambda p, h, m: "Não temos pizza. Temos X-Burger por R$ 19,90.")
    r = _chat("tem pizza?")
    assert r.json()["intent"] == "general_query"
    assert "Não temos pizza" in r.json()["response"]


def test_r4_item_de_lista_fora_do_catalogo_e_bloqueado(monkeypatch):
    monkeypatch.setattr(
        robo, "_call_llm",
        lambda p, h, m: "Opções:\n- X-Burger: R$ 19,90\n- Escondidinho de carne seca")
    r = _chat("o que vocês têm?")
    assert r.json()["intent"] == "unvalidated_reply_blocked"
    assert "Escondidinho" not in r.json()["response"]


def test_r5_link_do_modelo_sem_pedido_e_bloqueado(monkeypatch):
    monkeypatch.setattr(
        robo, "_call_llm",
        lambda p, h, m: "A taxa é R$ 5,00. Pede aqui: http://localhost:3001/teste-burger")
    r = _chat("qual a taxa de entrega?")
    assert "http://localhost:3001" not in r.json()["response"]


def test_r5_pergunta_de_preco_citando_cardapio_nao_anexa_link(monkeypatch):
    monkeypatch.setattr(robo, "_call_llm", lambda p, h, m: "Está R$ 19,90.")
    r = _chat("quanto custa o x-burger no cardápio?")
    assert "http://localhost:3001" not in r.json()["response"]


def test_r5_cliente_recusando_link_nao_recebe_link(monkeypatch):
    monkeypatch.setattr(robo, "_call_llm", lambda p, h, m: "Claro, sem problema.")
    r = _chat("não quero o link, só o horário")
    assert "http://localhost:3001" not in r.json()["response"]


def test_r5_fallbacks_sem_link_sem_pedido(monkeypatch):
    # Sem LLM (modo simulação) e com erro do LLM: saudação não ganha link.
    monkeypatch.delenv("GROQ_API_KEY")
    r = _chat("oi, boa noite")
    assert r.json()["intent"] == "mock_fallback"
    assert "http://localhost:3001" not in r.json()["response"]


def test_r5_erro_do_llm_sem_link_sem_pedido(monkeypatch):
    def boom(p, h, m):
        raise RuntimeError("provedor fora")
    monkeypatch.setattr(robo, "_call_llm", boom)
    r = _chat("oi, boa noite")
    assert r.json()["intent"] == "error"
    assert "http://localhost:3001" not in r.json()["response"]
    r2 = _chat("manda o cardápio")
    assert "http://localhost:3001/teste-burger" in r2.json()["response"]


def test_r6_pedido_pelo_whatsapp_e_guiado_sem_fingir(monkeypatch):
    called = []
    monkeypatch.setattr(robo, "_call_llm",
                        lambda p, h, m: called.append(m) or "Pedido registrado!")
    r = _chat("quero fazer um pedido")
    body = r.json()
    assert body["intent"] == "order_redirect_menu"
    assert "nenhum pedido foi criado" in body["response"]
    assert "não fecho" in body["response"]
    assert "http://localhost:3001/teste-burger" in body["response"]
    assert called == []  # nem passa pelo modelo: nada de fingir registro


def test_r6_quero_item_do_catalogo_e_guiado(monkeypatch):
    monkeypatch.setattr(robo, "_call_llm", lambda p, h, m: "Anotado!")
    r = _chat("quero 2 X-Burger")
    assert r.json()["intent"] == "order_redirect_menu"
    assert "nenhum pedido foi criado" in r.json()["response"]


def test_r6_pedido_guiado_tambem_sem_llm_e_sem_catalogo(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY")
    r = _chat("quero pedir um lanche")
    assert r.json()["intent"] == "order_redirect_menu"
    assert "http://localhost:3001/teste-burger" in r.json()["response"]

    async def down(slug):
        return None
    monkeypatch.setattr(robo, "_fetch_catalog", down)
    r2 = _chat("quero encomendar")
    assert r2.json()["intent"] == "order_redirect_menu"
    assert "nenhum pedido foi criado" in r2.json()["response"]


def test_r6_status_do_pedido_nao_e_pedido_novo(monkeypatch):
    monkeypatch.setattr(robo, "_call_llm", lambda p, h, m: "Vou verificar com a loja.")
    r = _chat("onde está meu pedido?")
    assert r.json()["intent"] == "general_query"
    assert "http://localhost:3001" not in r.json()["response"]


def test_r9_sessao_por_restaurant_id_sem_slug(monkeypatch):
    seen = []
    def fake_llm(prompt, history, message):
        seen.append(list(history))
        return "ok"
    monkeypatch.setattr(robo, "_call_llm", fake_llm)
    base = {**BODY, "slug": None}
    client.post("/robo/chat", json={**base, "message": "segredo A",
                                    "restaurant_id": "loja-a"}, headers=HEADERS)
    client.post("/robo/chat", json={**base, "message": "oi",
                                    "restaurant_id": "loja-b"}, headers=HEADERS)
    assert seen[1] == []
