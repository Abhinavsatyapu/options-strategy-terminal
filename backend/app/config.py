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
    alpaca_key: str = os.getenv("ALPACA_API_KEY_ID") or os.getenv("APCA_API_KEY_ID") or os.getenv("ALPACA_API_KEY") or ""
    alpaca_secret: str = os.getenv("ALPACA_API_SECRET_KEY") or os.getenv("APCA_API_SECRET_KEY") or os.getenv("ALPACA_SECRET_KEY") or ""
    alpaca_feed: str = (os.getenv("ALPACA_OPTIONS_FEED") or "indicative").lower()
    marketdata_token: str = os.getenv("MARKETDATA_TOKEN") or os.getenv("MARKETDATA_API_KEY") or ""
    marketdata_ttl: int = int(os.getenv("MARKETDATA_TTL", "15"))
    tradier_token: str = os.getenv("TRADIER_TOKEN", "")
    eulerpool_key: str = os.getenv("EULERPOOL_API_KEY", "")
    tradier_sandbox: bool = _b(os.getenv("TRADIER_SANDBOX"), False)
    finnhub_key: str = os.getenv("FINNHUB_API_KEY") or os.getenv("FINNHUB_KEY") or ""
    alphavantage_premium: bool = _b(os.getenv("ALPHAVANTAGE_PREMIUM"), False)  # free key = ~25 calls/day: earnings only
    options_providers: list = field(default_factory=lambda: [x.strip() for x in os.getenv("OPTIONS_PROVIDERS", "marketdata,alpaca,finnhub,alphavantage,tradier,yahoo,eulerpool,cboe").split(",") if x.strip()])
    database_url: str = os.getenv("DATABASE_URL", "sqlite:///./osit.db")
    app_password: str = os.getenv("APP_PASSWORD", "")
    cors_origins: list = field(default_factory=lambda: [x.strip() for x in os.getenv("CORS_ORIGINS", "*").split(",")])
    realtime_ttl: int = int(os.getenv("REALTIME_TTL", "5"))
    delayed_ttl: int = int(os.getenv("DELAYED_TTL", "30"))
    risk_free: float = float(os.getenv("RISK_FREE_RATE", "0.04"))
    session_secret: str = os.getenv("SESSION_SECRET", "change-me")


settings = Settings()
if "finnhub" not in settings.options_providers:  # added 2026-11-29: tried before the end-of-day sources
    settings.options_providers.insert(min(2, len(settings.options_providers)), "finnhub")
if "yahoo" not in settings.options_providers:  # added 2026-12-16: delayed intraday chains, ahead of end-of-day sources
    _i = settings.options_providers.index("eulerpool") if "eulerpool" in settings.options_providers else len(settings.options_providers)
    settings.options_providers.insert(_i, "yahoo")
for _p in ("alpaca", "marketdata"):  # live-capable feeds go first even if OPTIONS_PROVIDERS predates them
    if _p not in settings.options_providers:
        settings.options_providers.insert(0, _p)
