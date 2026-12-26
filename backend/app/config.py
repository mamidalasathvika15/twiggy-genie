"""All settings come from environment variables; every one has a safe local default."""

import os
from dataclasses import dataclass, field
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    """Read backend/.env if present. Real environment variables win."""
    path = BACKEND_DIR / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


_load_dotenv()


def _bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


def _database_url() -> str:
    url = os.getenv("DATABASE_URL") or f"sqlite:///{BACKEND_DIR / 'twiggy.db'}"
    # Render and Neon hand out postgres:// or postgresql://; SQLAlchemy needs the driver name.
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix) :]
    return url


@dataclass(frozen=True)
class Settings:
    database_url: str = field(default_factory=_database_url)
    port: int = int(os.getenv("PORT", "8000"))
    data_dir: Path = BACKEND_DIR / "data"
    frontend_dist: Path = Path(os.getenv("FRONTEND_DIST", str(BACKEND_DIR.parent / "frontend" / "dist")))
    cookie_secure: bool = _bool("COOKIE_SECURE", False)

    # Safety rules
    confirmation_ttl_seconds: int = int(os.getenv("CONFIRMATION_TTL_SECONDS", "600"))
    high_value_limit: int = 2000
    max_quantity: int = 20
    eval_token_enabled: bool = _bool("EVAL_TOKEN_ENABLED", True)

    rate_limits_enabled: bool = _bool("RATE_LIMITS_ENABLED", True)

    # Delivery model: travel = road distance / average speed
    road_factor: float = 1.3
    rider_kmph: float = 25.0
    max_delivery_km: float = 40.0

    # Order simulator: seconds spent in each state before moving to the next
    sim_placed: float = float(os.getenv("SIM_PLACED_SECONDS", "30"))
    sim_accepted: float = float(os.getenv("SIM_ACCEPTED_SECONDS", "30"))
    sim_preparing: float = float(os.getenv("SIM_PREPARING_SECONDS", "40"))
    sim_out_for_delivery: float = float(os.getenv("SIM_OUT_FOR_DELIVERY_SECONDS", "50"))

    # Genie
    llm_api_key: str = os.getenv("LLM_API_KEY", "")
    llm_base_url: str = os.getenv("LLM_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai/")
    llm_model: str = os.getenv("LLM_MODEL", "gemini-3.5-flash-lite")
    llm_input_usd_per_m: float = float(os.getenv("LLM_INPUT_USD_PER_M", "0"))
    llm_output_usd_per_m: float = float(os.getenv("LLM_OUTPUT_USD_PER_M", "0"))
    # Genie calls the same MCP endpoint that outside assistants use.
    mcp_url: str = os.getenv("MCP_URL", "")

    @property
    def llm_enabled(self) -> bool:
        return bool(self.llm_api_key)


settings = Settings()
