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
# taxa de entrega, horário ou preço NÃO é pedido de link — nem quando a
# pergunta cita a palavra "cardápio" ("quanto custa o X no cardápio?").
LINK_REQUEST_RE = re.compile(
    r"(\blink\b"
    r"|\b(manda|envia|passa|mostra|quero|queria|preciso|ver|abrir|acessar|tem|onde|qual)\b"
    r"[^.?!]{0,30}\b(cardapio|menu)\b"
    r"|\b(cardapio|menu)\b[^.?!]{0,20}\b(digital|online|por favor|pfv)\b"
    r"|^(oi|ola|bom dia|boa tarde|boa noite)?\s*(o\s+)?(cardapio|menu)\s*[.!?]*$"
    r"|\b(onde|como)\s+(peco|pedir|faco|fazer)\b"
    r"|\bcomo\s+faco\s+para\s+pedir\b)"
)
LINK_NEGATION_RE = re.compile(
    r"\b(nao|nunca)\s+(quero|preciso|manda|envia|passa)\b[^.?!]{0,20}\b(link|cardapio|menu)\b"
    r"|\bsem\s+(o\s+)?(link|cardapio|menu)\b"
)
# Intenção de fechar pedido na conversa. O robô NÃO cria pedido (R6 do
# BDD): a resposta é determinística, diz isso com todas as letras e guia
# para o cardápio, em vez de fingir que registrou alguma coisa.
ORDER_REQUEST_RE = re.compile(
    r"\b(quero|queria|vou|gostaria de|preciso|posso)\s+"
    r"(pedir|fazer\s+(um\s+|o\s+)?pedido|encomendar|comprar)\b"
    r"|\b(faz|faca|monta|registra|anota)\s+(um\s+|o\s+|meu\s+)?pedido\b"
    r"|\bpedir\s+(um|uma|dois|duas|\d+)\b"
    r"|\bcomo\s+(peco|pedir|faco\s+para\s+pedir)\b"
    r"|\bme\s+ve\s+(um|uma|dois|duas|\d+)\b"
)
ORDER_INFO_RE = re.compile(
    r"\b(quero|queria|preciso)\s+(saber|conhecer|perguntar|tirar)\b"
    r"|\b(meu pedido|status do pedido|cancelar|cancela|atrasou|chegou|"
    r"onde esta|acompanhar)\b[^.?!]{0,30}\bpedido\b"
    r"|\bpedido\b[^.?!]{0,30}\b(atrasado|chegou|cancelar|status)\b"
)
PRICE_RES = (
    re.compile(r"R\$\s*(\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?|\d+(?:[.,]\d{1,2})?)"),
    re.compile(r"(?<![\d.,])(\d{1,3}(?:\.\d{3})*,\d{2}|\d+\.\d{2})(?![\d])"
               r"(?=\s*(?:reais|no pix|no cartao|a vista|por\b|!|\.|$|,|\)))"),
    re.compile(r"(?<![\d.,])(\d+(?:[.,]\d{1,2})?)\s+reais\b"),
)
URL_RE = re.compile(r"https?://\S+")
DOMAIN_RE = re.compile(
    r"\b[\w-]+(?:\.[\w-]+)*\.(?:com\.br|com|net|org|io|dev|app|link|site|store|delivery)"
    r"(?:/\S*)?"
)
# Pratos/bebidas comuns: se o modelo cita um que não existe no catálogo
# (nome, categoria, descrição ou opção), a resposta é invenção — mesmo
# sem preço ou com preço igual ao de outro item. Negação honesta
# ("não temos pizza") passa.
DISH_WORDS = (
    "pizza", "sushi", "sashimi", "temaki", "acai", "pastel", "coxinha",
    "esfirra", "esfiha", "yakisoba", "lasanha", "macarrao", "espaguete",
    "risoto", "feijoada", "churrasco", "picanha", "salmao", "camarao",
    "marmita", "tapioca", "crepe", "waffle", "panqueca", "omelete",
    "salada", "sopa", "caldo", "sorvete", "milkshake", "milk-shake",
    "suco", "refrigerante", "cerveja", "vinho", "caipirinha", "bolo",
    "torta", "brownie", "pudim", "brigadeiro", "sanduiche", "hamburguer",
    "burger", "hot dog", "cachorro-quente", "batata frita", "frango frito",
    "kibe", "empada", "pao de queijo", "croissant", "donut", "churros",
)
NEGATION_WORDS = ("nao temos", "nao tem", "nao vendemos", "nao oferecemos",
                  "nao trabalhamos", "infelizmente", "sem ", "nao esta",
                  "nao disponivel", "indisponivel", "nao consta")
GENERIC_LIST_WORDS = (
    "horario", "funcionamento", "entrega", "taxa", "pagamento", "pix",
    "cartao", "dinheiro", "endereco", "pedido minimo", "tempo", "aberto",
    "fechado", "retirada", "balcao", "atendente", "whatsapp", "telefone",
    "promocao", "promocoes", "cardapio", "menu", "link", "preco", "valor",
)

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


def _wants_order(message: str, catalog: Optional[dict] = None) -> bool:
    """Cliente tentando fechar pedido na conversa (não é pedido de info)."""
    normalized = _normalize(message)
    if ORDER_INFO_RE.search(normalized):
        return False
    if ORDER_REQUEST_RE.search(normalized):
        return True
    # "quero 2 X-Burger" / "quero um X-Burger": querer + item do catálogo.
    if catalog and re.search(r"\b(quero|queria|me ve)\b", normalized):
        for product in catalog.get("products") or []:
            name = _normalize(str(product.get("name") or ""))
            if name and name in normalized:
                return True
    return False


def _wants_link(message: str, catalog: Optional[dict] = None) -> bool:
    normalized = _normalize(message)
    if LINK_NEGATION_RE.search(normalized):
        return False
    if _wants_order(message, catalog):
        return True
    return bool(LINK_REQUEST_RE.search(normalized))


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


def _price_cents(raw: str) -> int:
    if "," in raw:
        return round(float(raw.replace(".", "").replace(",", ".")) * 100)
    return round(float(raw) * 100)


def _catalog_vocabulary(catalog: Optional[dict]) -> str:
    """Texto normalizado de tudo que existe de verdade na loja."""
    if not catalog:
        return ""
    parts = [str((catalog.get("restaurant") or {}).get("name") or "")]
    parts += [str(c.get("name") or "") for c in catalog.get("categories") or []]
    for product in catalog.get("products") or []:
        parts.append(str(product.get("name") or ""))
        parts.append(str(product.get("description") or ""))
        parts += [str(s.get("size_name") or "") for s in product.get("sizes") or []]
        for group in product.get("option_groups") or []:
            parts.append(str(group.get("name") or ""))
            parts += [str(o.get("name") or "") for o in group.get("options") or []]
    return _normalize(" | ".join(parts))


def _catalog_names(catalog: Optional[dict]) -> list:
    names = []
    if not catalog:
        return names
    names.append(_normalize(str((catalog.get("restaurant") or {}).get("name") or "")))
    names += [_normalize(str(c.get("name") or "")) for c in catalog.get("categories") or []]
    for product in catalog.get("products") or []:
        names.append(_normalize(str(product.get("name") or "")))
        for group in product.get("option_groups") or []:
            names += [_normalize(str(o.get("name") or "")) for o in group.get("options") or []]
    return [n for n in names if n]


def _validate_reply(
    reply: str,
    catalog: Optional[dict],
    link: Optional[str],
    wants_link: bool = False,
    user_message: str = "",
) -> Optional[str]:
    """None se a resposta do modelo é segura; senão o motivo da recusa.

    A instrução no prompt não é garantia. Derruba a resposta inteira:
    preço citado fora do catálogo real (em qualquer formato: "R$ 49",
    "49,90", "49 reais"), link estranho, link do cardápio sem o cliente
    ter pedido, prato que não existe na loja citado como se existisse
    (mesmo sem preço, ou com preço igual ao de outro item) e item de
    lista que não está no catálogo. Quem chama troca por fallback
    honesto; invenção nunca é repassada.
    """
    text = reply or ""
    normalized = _normalize(text)
    allowed = _catalog_prices(catalog)
    for pattern in PRICE_RES:
        for raw in pattern.findall(text):
            if _price_cents(raw) not in allowed:
                return "preco_fora_do_catalogo"
    for found in URL_RE.findall(text):
        cleaned = found.rstrip(".,)")
        if not link or cleaned != link:
            return "link_estranho"
        if not wants_link:
            return "link_sem_pedido"
    link_host_path = re.sub(r"^https?://", "", link) if link else None
    for found in DOMAIN_RE.findall(_normalize(text)):
        if link_host_path and found.rstrip(".,)") == _normalize(link_host_path):
            if not wants_link:
                return "link_sem_pedido"
            continue
        return "link_estranho"

    vocabulary = _catalog_vocabulary(catalog)
    names = _catalog_names(catalog)

    # Prato citado como existente sem estar no catálogo.
    for sentence in re.split(r"[.!?\n]", normalized):
        if any(neg in sentence for neg in NEGATION_WORDS):
            continue
        for dish in DISH_WORDS:
            if dish in sentence and dish not in vocabulary:
                return "item_fora_do_catalogo"
    # Cliente perguntou por prato que a loja não tem e o modelo confirmou
    # sem citar o prato ("Temos sim!"): também é invenção.
    user_normalized = _normalize(user_message)
    asked_missing = any(
        dish in user_normalized and dish not in vocabulary for dish in DISH_WORDS
    )
    if asked_missing and not any(neg in normalized for neg in NEGATION_WORDS):
        if re.search(r"\b(temos|tem sim|sim|disponivel|pode pedir|claro)\b", normalized):
            return "item_fora_do_catalogo"

    # Item de lista (bullet/numerado) ou nome em negrito com preço que
    # não corresponde a nada do catálogo.
    for line in text.splitlines():
        line_norm = _normalize(line)
        is_bullet = bool(re.match(r"\s*(?:[-*•]|\d+[.)])\s+", line))
        bold_names = re.findall(r"\*\*([^*]{2,60})\*\*", line)
        candidates = []
        if is_bullet:
            candidates.append(re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", line_norm))
        if bold_names and any(p.search(line) for p in PRICE_RES):
            candidates += [_normalize(b) for b in bold_names]
        for candidate in candidates:
            candidate = re.sub(r"r\$\s*[\d.,]+", "", candidate).strip(" :–—-")
            if len(candidate) < 3:
                continue
            if any(name in candidate or candidate in name for name in names):
                continue
            if any(word in candidate for word in GENERIC_LIST_WORDS):
                continue
            return "item_fora_do_catalogo"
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

    catalog = await _fetch_catalog(slug) if slug else None
    wants_link = _wants_link(payload.message, catalog)

    # R6: pedido pela conversa não é criado aqui. Resposta determinística
    # em qualquer modo (com ou sem LLM/catálogo), explícita de que nada
    # foi registrado, guiando para finalizar no cardápio.
    if _wants_order(payload.message, catalog):
        reply = (
            "Consigo te ajudar com informações por aqui, mas ainda não fecho "
            "nem registro pedido nesta conversa — nenhum pedido foi criado. "
        )
        if link:
            reply += (
                "Para pedir de verdade, escolha os itens e finalize no "
                f"cardápio: {link}"
            )
        else:
            reply += (
                "Para pedir de verdade, use o link do cardápio da loja ou "
                "chame um atendente."
            )
        _remember(session_key, payload.message, reply)
        return ChatResponse(session_id=payload.session_id, response=reply,
                            intent="order_redirect_menu")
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
        "no contexto, diga que não tem essa informação e sugira um atendente "
        "humano. Não inclua link nem endereço de site na resposta e nunca diga "
        "que um pedido foi registrado ou confirmado: pedidos só são fechados "
        "no cardápio. Respostas curtas, cordiais, em português.\n\n"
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

    refusal = _validate_reply(reply, catalog, link, wants_link, payload.message)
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
