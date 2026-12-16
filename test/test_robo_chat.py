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


def test_catalogo_fora_do_ar_responde_com_link(monkeypatch):
    async def down(slug):
        return None
    monkeypatch.setattr(robo, "_fetch_catalog", down)
    r = client.post("/robo/chat", json=BODY, headers=HEADERS)
    assert r.status_code == 200
    assert r.json()["intent"] == "catalog_unavailable"
    assert "http://localhost:3001/teste-burger" in r.json()["response"]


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
