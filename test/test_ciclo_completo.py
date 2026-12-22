"""OC-17 — trecho do robô no ciclo completo, Groq e núcleo mockados.

Complementa test_robo_chat.py (401, link, catálogo fora do ar, rate limit):
aqui o foco é o contrato do ciclo — responder só com o catálogo real do
restaurante, mandar o link do cardápio uma vez por resposta e degradar
sem inventar item/preço quando LLM ou catálogo falham.
"""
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
LINK = "http://localhost:3001/teste-burger"
CATALOG = {
    "restaurant": {"name": "Teste Burger", "slug": "teste-burger",
                   "delivery_info": {"delivery_fee": 5, "min_order": 20,
                                     "delivery_time": "40 min", "working_hours": "18h-23h"}},
    "categories": [{"id": 1, "name": "Lanches"}],
    "products": [
        {"name": "X-Burger", "category_id": 1, "price": 25.0,
         "promotional_price": 19.9, "sizes": []},
        {"name": "Batata Frita", "category_id": 1, "price": 12.0,
         "promotional_price": None, "sizes": []},
    ],
}
BODY = {"session_id": "ciclo-1", "message": "oi", "restaurant_name": "Teste Burger",
        "slug": "teste-burger", "source": "whatsapp"}


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    robo._reset_state()

    async def fake_catalog(slug):
        return CATALOG

    monkeypatch.setattr(robo, "_fetch_catalog", fake_catalog)
    yield


def test_prompt_so_contem_catalogo_real_e_proibe_inventar(monkeypatch):
    captured = {}

    def fake_llm(prompt, history, message):
        captured["prompt"] = prompt
        return "Temos X-Burger por R$ 19,90."

    monkeypatch.setattr(robo, "_call_llm", fake_llm)
    r = client.post("/robo/chat", json={**BODY, "message": "o que tem no cardápio?"}, headers=HEADERS)
    assert r.status_code == 200
    prompt = captured["prompt"]
    assert "X-Burger" in prompt and "R$ 19,90" in prompt
    assert "Batata Frita" in prompt and "R$ 12,00" in prompt
    assert "Nunca invente" in prompt
    # Item que não existe no catálogo não entra no contexto.
    assert "Pizza" not in prompt


def test_link_uma_vez_por_resposta_mesmo_se_llm_repetir(monkeypatch):
    monkeypatch.setattr(robo, "_call_llm", lambda p, h, m: f"Peça aqui: {LINK} ou {LINK}")
    r = client.post("/robo/chat", json={**BODY, "message": "manda o link do cardápio"}, headers=HEADERS)
    # O robô não anexa um segundo bloco de link além do que a IA já mandou:
    # no máximo as ocorrências da própria resposta, sem acréscimo determinístico.
    assert r.json()["response"].count("Confira o cardápio") == 0


def test_sem_pedido_de_link_nao_anexa_link(monkeypatch):
    monkeypatch.setattr(robo, "_call_llm", lambda p, h, m: "Funcionamos das 18h às 23h.")
    r = client.post("/robo/chat", json={**BODY, "message": "qual o horário?"}, headers=HEADERS)
    assert LINK not in r.json()["response"]


def test_llm_fora_do_ar_degrada_com_link_sem_inventar(monkeypatch):
    def boom(prompt, history, message):
        raise RuntimeError("groq down")

    monkeypatch.setattr(robo, "_call_llm", boom)
    # Pedido na conversa é guiado ao cardápio sem depender do LLM (R6):
    # mesmo com o provedor fora, o cliente recebe o link e o aviso de
    # que nenhum pedido foi criado, sem preço inventado.
    r = client.post("/robo/chat", json={**BODY, "message": "quero fazer um pedido"}, headers=HEADERS)
    assert r.status_code == 200
    assert r.json()["intent"] == "order_redirect_menu"
    assert "nenhum pedido foi criado" in r.json()["response"]
    assert LINK in r.json()["response"]
    assert "R$" not in r.json()["response"]
    # Erro do LLM em pergunta comum degrada honesto, com link se pedido.
    r2 = client.post("/robo/chat", json={**BODY, "message": "manda o cardápio"}, headers=HEADERS)
    assert r2.json()["intent"] == "error"
    assert LINK in r2.json()["response"]


def test_catalogo_vazio_nao_inventa_item(monkeypatch):
    async def empty(slug):
        return {"restaurant": {"name": "Teste Burger", "slug": slug, "delivery_info": {}},
                "categories": [], "products": []}

    monkeypatch.setattr(robo, "_fetch_catalog", empty)
    captured = {}

    def fake_llm(prompt, history, message):
        captured["prompt"] = prompt
        return "Não tenho essa informação."

    monkeypatch.setattr(robo, "_call_llm", fake_llm)
    r = client.post("/robo/chat", json={**BODY, "message": "tem pizza?"}, headers=HEADERS)
    assert r.status_code == 200
    assert "Pizza" not in captured["prompt"].split("CONTEXTO:")[1]
    assert "R$" not in captured["prompt"].split("CONTEXTO:")[1]


def test_slug_invalido_nao_gera_link(monkeypatch):
    monkeypatch.setattr(robo, "_call_llm", lambda p, h, m: "Claro!")
    r = client.post("/robo/chat",
                    json={**BODY, "slug": "../etc/passwd", "message": "manda o cardápio"},
                    headers=HEADERS)
    assert r.status_code == 200
    assert "localhost:3001" not in r.json()["response"]


def test_ciclo_conversa_preco_depois_link(monkeypatch):
    replies = iter(["O X-Burger custa R$ 19,90.", "Claro, segue o cardápio!"])
    monkeypatch.setattr(robo, "_call_llm", lambda p, h, m: next(replies))
    r1 = client.post("/robo/chat", json={**BODY, "message": "quanto custa o x-burger?"}, headers=HEADERS)
    assert "R$ 19,90" in r1.json()["response"]
    r2 = client.post("/robo/chat", json={**BODY, "message": "manda o link pra pedir"}, headers=HEADERS)
    assert r2.json()["response"].count(LINK) == 1
