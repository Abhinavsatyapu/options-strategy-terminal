import os
from dataclasses import dataclass, field


def _b(v, d=False):
    if v is None:
        return d
    return str(v).lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    alphavantage_key: str = (os.getenv("ALPHAVANTAGE_API_KEY") or os.getenv("ALPHA_VANTAGE_API_KEY") or os.getenv("ALPHA_VANTAGE_KEY")
                             or os.getenv("ALPHAVANTAGE_KEY") or os.getenv("AV_API_KEY") or "")
    tradier_token: str = os.getenv("TRADIER_TOKEN", "")
    eulerpool_key: str = os.getenv("EULERPOOL_API_KEY", "")
    tradier_sandbox: bool = _b(os.getenv("TRADIER_SANDBOX"), False)
    options_providers: list = field(default_factory=lambda: [x.strip() for x in os.getenv("OPTIONS_PROVIDERS", "alphavantage,tradier,eulerpool,cboe").split(",") if x.strip()])
    database_url: str = os.getenv("DATABASE_URL", "sqlite:///./osit.db")
    app_password: str = os.getenv("APP_PASSWORD", "")
    cors_origins: list = field(default_factory=lambda: [x.strip() for x in os.getenv("CORS_ORIGINS", "*").split(",")])
    realtime_ttl: int = int(os.getenv("REALTIME_TTL", "5"))
    delayed_ttl: int = int(os.getenv("DELAYED_TTL", "30"))
    risk_free: float = float(os.getenv("RISK_FREE_RATE", "0.04"))
    session_secret: str = os.getenv("SESSION_SECRET", "change-me")


settings = Settings()
