"""
Entry point para o microsserviço Robô de Atendimento IA.
Roda de forma independente, conteinerizado, sem dependência do backend principal.
"""
import logging
import os

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

load_dotenv()

from logging_config import configure_logging
from router import router

configure_logging()
logger = logging.getLogger(__name__)

app = FastAPI(
    title="Robô de Atendimento IA",
    description="Atendimento com base no catalogo real do nucleo, via Groq",
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
)


def _allowed_origins() -> tuple[list[str], bool]:
    """Parse ALLOWED_ORIGINS and never allow a wildcard in production."""
    raw = os.getenv("ALLOWED_ORIGINS", "http://localhost:3000")
    origins = [o.strip().rstrip("/") for o in raw.split(",") if o.strip()]
    is_production = os.getenv("APP_ENV", "development").strip().lower() == "production"
    if is_production:
        filtered = [o for o in origins if o != "*"]
        if len(filtered) != len(origins):
            logger.warning("Wildcard CORS origin ignored in production")
        origins = filtered
    has_wildcard = "*" in origins
    return origins, not has_wildcard


_origins, _allow_credentials = _allowed_origins()

app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins,
    allow_credentials=_allow_credentials,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-Internal-Api-Key"],
)


@app.get("/")
async def root():
    return {"service": "robo_ia_atendimento", "status": "running"}


@app.get("/health")
async def health():
    return {"status": "healthy", "service": "robo_ia_atendimento"}


app.include_router(router)


if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("PORT", 8002))
    uvicorn.run("main:app", host="0.0.0.0", port=port, reload=False)
