"""Router do Robô de Atendimento IA.

O robô só responde com base no catálogo real do restaurante, buscado no
núcleo (app-appetito-backend) pelo slug. O link do cardápio entra de
forma determinística, sem depender da IA. Chamadas exigem a chave
interna compartilhada com o núcleo.
"""

import asyncio
import hmac
import logging
import os
import re
import time
import unicodedata
from typing import Optional

import httpx
from dotenv import load_dotenv
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

load_dotenv()
logger = logging.getLogger(__name__)

router = APIRouter(prefix="/robo", tags=["Customer Service Robot AI"])

CATALOG_CACHE_TTL_SECONDS = 60
HISTORY_MAX_MESSAGES = 6
HISTORY_MAX_SESSIONS = 500
HISTORY_TTL_SECONDS = 3600
RATE_LIMIT_MESSAGES = 20
RATE_LIMIT_WINDOW_SECONDS = 600
CONTEXT_MAX_PRODUCTS = 60
CONTEXT_MAX_CHARS = 6000
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")
# Link só quando o cliente pede cardápio/link ou quer pedir. Perguntar
# taxa de entrega, horário ou preço NÃO é pedido de link.
LINK_WORDS = (
    "cardapio", "link", "menu", "pedir", "fazer um pedido",
    "fazer pedido", "quero comprar", "encomendar", "onde peco",
    "como peco", "como pedir",
)
PRICE_RE = re.compile(r"R\$\s*(\d{1,3}(?:\.\d{3})*,\d{2}|\d+,\d{2}|\d+\.\d{2})")
URL_RE = re.compile(r"https?://\S+")

_catalog_cache: dict = {}
_history: dict = {}
_rate: dict = {}


class ChatRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=128)
    message: str = Field(min_length=1, max_length=1000)
    restaurant_name: Optional[str] = Field(default="nosso restaurante", max_length=120)
    restaurant_id: Optional[str] = Field(default=None, max_length=64)
    slug: Optional[str] = Field(default=None, max_length=80)
    source: Optional[str] = Field(default="website", max_length=32)


class ChatResponse(BaseModel):
    session_id: str
    response: str
    intent: str


SOURCE_PROMPTS = {
    "whatsapp": "Você está atendendo um cliente via WhatsApp. Seja direto e use emojis com moderação.",
    "facebook": "Você está atendendo um cliente via Facebook Messenger. Mantenha tom profissional e amigável.",
    "instagram": "Você está atendendo um cliente via Instagram Direct. Use linguagem jovem e descontraída.",
    "telegram": "Você está atendendo um cliente via Telegram. Seja objetivo e claro.",
    "website": "Você está atendendo um cliente via chat do site. Seja prestativo e educado.",
}


def _reset_state() -> None:
    """Limpa caches em memória (usado pelos testes)."""
    _catalog_cache.clear()
    _history.clear()
    _rate.clear()


def _require_internal_key(x_internal_api_key: Optional[str]) -> None:
    expected = os.environ.get("ROBO_API_KEY", "")
    if not expected:
        raise HTTPException(status_code=503, detail="Serviço não configurado.")
    if not x_internal_api_key or not hmac.compare_digest(x_internal_api_key, expected):
        raise HTTPException(status_code=401, detail="Não autorizado.")


def _session_key(payload: "ChatRequest") -> str:
    """Histórico e rate limit por restaurante + telefone/sessão.

    Sem o restaurante na chave, o mesmo cliente falando com duas lojas
    vazava o histórico de uma para o prompt da outra.
    """
    restaurant = payload.slug or payload.restaurant_id or payload.restaurant_name or "sem-loja"
    return f"{restaurant}:{payload.session_id}"


def _check_rate_limit(session_id: str) -> None:
    now = time.monotonic()
    stamps = [t for t in _rate.get(session_id, []) if now - t < RATE_LIMIT_WINDOW_SECONDS]
    if len(stamps) >= RATE_LIMIT_MESSAGES:
        _rate[session_id] = stamps
        raise HTTPException(status_code=429, detail="Muitas mensagens. Aguarde um pouco.")
    stamps.append(now)
    _rate[session_id] = stamps


def _normalize(text: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c)
    )


def _wants_link(message: str) -> bool:
    normalized = _normalize(message)
    return any(word in normalized for word in LINK_WORDS)


def _menu_link(slug: Optional[str]) -> Optional[str]:
    if not slug or not SLUG_RE.match(slug):
        return None
    base = os.environ.get("MENU_BASE_URL", "http://localhost:3001").rstrip("/")
    return f"{base}/{slug}"


def _append_link(response: str, link: Optional[str]) -> str:
    if not link or link in response:
        return response
    return f"{response.rstrip()}\n\nConfira o cardápio e faça seu pedido: {link}"


async def _fetch_catalog(slug: str) -> Optional[dict]:
    """Catálogo público do núcleo, com cache curto por slug."""
    now = time.monotonic()
    cached = _catalog_cache.get(slug)
    if cached and now - cached[0] < CATALOG_CACHE_TTL_SECONDS:
        return cached[1]
    backend = os.environ.get("BACKEND_API_URL", "http://127.0.0.1:8003").rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            resp = await client.get(f"{backend}/catalog/{slug}")
        if resp.status_code != 200:
            return None
        data = resp.json()
    except Exception:
        logger.warning("catalog fetch failed for slug=%s", slug)
        return None
    _catalog_cache[slug] = (now, data)
    return data


def _money(value) -> Optional[str]:
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return None
    if amount <= 0:
        return None
    return f"R$ {amount:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _catalog_context(catalog: dict) -> str:
    restaurant = catalog.get("restaurant") or {}
    info = restaurant.get("delivery_info") or {}
    lines = [f"Restaurante: {restaurant.get('name', '')}"]
    if info.get("working_hours"):
        lines.append(f"Horário de funcionamento: {info['working_hours']}")
    if info.get("delivery_time"):
        lines.append(f"Tempo de entrega: {info['delivery_time']}")
    fee = _money(info.get("delivery_fee"))
    if fee:
        lines.append(f"Taxa de entrega: {fee}")
    minimum = _money(info.get("min_order"))
    if minimum:
        lines.append(f"Pedido mínimo: {minimum}")

    categories = {c.get("id"): c.get("name") for c in catalog.get("categories") or []}
    lines.append("Cardápio (itens e preços reais):")
    for product in (catalog.get("products") or [])[:CONTEXT_MAX_PRODUCTS]:
        price = _money(product.get("promotional_price")) or _money(product.get("price"))
        category = categories.get(product.get("category_id"))
        item = f"- {product.get('name', '')}"
        if category:
            item += f" ({category})"
        if price:
            item += f": {price}"
        sizes = product.get("sizes") or []
        size_bits = []
        for size in sizes[:6]:
            size_price = _money(size.get("price"))
            if size.get("size_name") and size_price:
                size_bits.append(f"{size['size_name']} {size_price}")
        if size_bits:
            item += " | tamanhos: " + ", ".join(size_bits)
        lines.append(item)
    return "\n".join(lines)[:CONTEXT_MAX_CHARS]


def _history_messages(session_id: str) -> list:
    now = time.monotonic()
    entry = _history.get(session_id)
    if not entry or now - entry[0] > HISTORY_TTL_SECONDS:
        return []
    return list(entry[1])


def _remember(session_id: str, user_message: str, reply: str) -> None:
    now = time.monotonic()
    expired = [k for k, v in _history.items() if now - v[0] > HISTORY_TTL_SECONDS]
    for key in expired:
        del _history[key]
    messages = _history_messages(session_id)
    messages.append(("cliente", user_message))
    messages.append(("assistente", reply))
    _history[session_id] = (now, messages[-HISTORY_MAX_MESSAGES:])
    while len(_history) > HISTORY_MAX_SESSIONS:
        oldest = min(_history, key=lambda k: _history[k][0])
        del _history[oldest]


def _catalog_prices(catalog: Optional[dict]) -> set:
    """Todos os valores em centavos que o robô pode citar."""
    prices = set()
    if not catalog:
        return prices
    info = (catalog.get("restaurant") or {}).get("delivery_info") or {}
    values = [info.get("delivery_fee"), info.get("min_order")]
    for product in catalog.get("products") or []:
        values += [product.get("price"), product.get("promotional_price")]
        values += [s.get("price") for s in product.get("sizes") or []]
        for group in product.get("option_groups") or []:
            values += [o.get("price_addition") for o in group.get("options") or []]
    for value in values:
        try:
            amount = float(value)
        except (TypeError, ValueError):
            continue
        if amount > 0:
            prices.add(round(amount * 100))
    return prices


def _validate_reply(reply: str, catalog: Optional[dict], link: Optional[str]) -> Optional[str]:
    """None se a resposta do modelo é segura; senão o motivo da recusa.

    A instrução no prompt não é garantia: preço citado fora do catálogo
    real ou link estranho ao cardápio derrubam a resposta inteira.
    """
    allowed = _catalog_prices(catalog)
    for raw in PRICE_RE.findall(reply or ""):
        cents = round(float(raw.replace(".", "").replace(",", ".")) * 100) \
            if "," in raw else round(float(raw) * 100)
        if cents not in allowed:
            return "preco_fora_do_catalogo"
    for found in URL_RE.findall(reply or ""):
        if not link or found.rstrip(".,)") != link:
            return "link_estranho"
    return None


def _call_llm(system_prompt: str, history: list, message: str) -> str:
    """Chamada ao Groq; isolada para os testes mockarem sem rede."""
    from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
    from langchain_openai import ChatOpenAI

    llm = ChatOpenAI(
        model="llama-3.3-70b-versatile",
        api_key=os.environ["GROQ_API_KEY"],
        base_url="https://api.groq.com/openai/v1",
        temperature=0.2,
        max_tokens=500,
        timeout=20,
    )
    messages = [SystemMessage(content=system_prompt)]
    for role, text in history:
        messages.append(
            HumanMessage(content=text) if role == "cliente" else AIMessage(content=text)
        )
    messages.append(HumanMessage(content=message))
    return str(llm.invoke(messages).content)


@router.post("/chat", response_model=ChatResponse)
async def chat_with_robot(
    payload: ChatRequest,
    x_internal_api_key: Optional[str] = Header(default=None),
) -> ChatResponse:
    _require_internal_key(x_internal_api_key)
    if not payload.message.strip():
        raise HTTPException(status_code=400, detail="A mensagem não pode ser vazia.")
    session_key = _session_key(payload)
    _check_rate_limit(session_key)

    slug = payload.slug if payload.slug and SLUG_RE.match(payload.slug) else None
    link = _menu_link(slug)
    wants_link = _wants_link(payload.message)

    catalog = await _fetch_catalog(slug) if slug else None
    if slug and catalog is None:
        reply = (
            f"Olá! Sou o assistente virtual de {payload.restaurant_name}. "
            "Não consegui carregar o cardápio agora. "
            "Se preferir, chame um atendente."
        )
        if wants_link:
            reply = _append_link(reply, link)
        _remember(session_key, payload.message, reply)
        return ChatResponse(session_id=payload.session_id, response=reply, intent="catalog_unavailable")

    groq_api_key = os.environ.get("GROQ_API_KEY", "")
    if not groq_api_key or "sua-chave" in groq_api_key:
        reply = (
            f"Olá! Sou o assistente virtual de {payload.restaurant_name}. "
            "Estou em modo de simulação no momento."
        )
        if wants_link:
            reply = _append_link(reply, link)
        _remember(session_key, payload.message, reply)
        return ChatResponse(session_id=payload.session_id, response=reply, intent="mock_fallback")

    source = payload.source or "website"
    channel_hint = SOURCE_PROMPTS.get(source, SOURCE_PROMPTS["website"])
    context = _catalog_context(catalog) if catalog else "Sem catálogo disponível."
    system_prompt = (
        f"Você é o assistente virtual de atendimento de {payload.restaurant_name}. "
        f"{channel_hint} "
        "Responda SOMENTE com base no contexto real abaixo. Nunca invente item, "
        "preço, horário, taxa ou forma de pagamento. Se a informação não estiver "
        "no contexto, diga que não tem essa informação e sugira o cardápio pelo "
        "link ou um atendente humano. Respostas curtas, cordiais, em português.\n\n"
        f"CONTEXTO:\n{context}"
    )
    history = _history_messages(session_key)
    try:
        reply = await asyncio.to_thread(_call_llm, system_prompt, history, payload.message)
    except Exception:
        logger.exception("llm call failed")
        reply = "Desculpe, ocorreu um erro técnico. Tente de novo ou chame um atendente."
        reply = _append_link(reply, link) if wants_link else reply
        return ChatResponse(session_id=payload.session_id, response=reply, intent="error")

    refusal = _validate_reply(reply, catalog, link)
    if refusal:
        logger.warning("llm reply recusada motivo=%s slug=%s", refusal, slug)
        reply = (
            "Não tenho essa informação confirmada no cardápio da loja. "
            "Posso te passar o link do cardápio ou chamar um atendente, como prefere?"
        )
        if wants_link:
            reply = _append_link(reply, link)
        _remember(session_key, payload.message, reply)
        return ChatResponse(session_id=payload.session_id, response=reply,
                            intent="unvalidated_reply_blocked")
    if wants_link:
        reply = _append_link(reply, link)
    _remember(session_key, payload.message, reply)
    return ChatResponse(session_id=payload.session_id, response=reply, intent="general_query")
