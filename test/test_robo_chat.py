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
