from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore")
    fyers_client_id: str = ""
    fyers_secret_key: str = ""
    fyers_redirect_uri: str = "http://127.0.0.1:8000/auth/fyers/callback"
    fyers_access_token: str = ""
    database_path: str = "data/aitradingbot.sqlite3"
    app_host: str = "127.0.0.1"
    app_port: int = 8000
    app_secret_key: str = "change-me"
    live_orders_enabled: bool = False
    trading_api_key: str = ""
    fyers_requests_per_second: float = 4.0
    fyers_requests_per_minute: int = 45
    openai_api_key: str = ""
    llm_model: str = ""
    nse_holidays: str = ""
    bse_holidays: str = ""

@lru_cache
def get_settings() -> Settings:
    # Credentials are read from process environment only; no dotenv loading.
    return Settings()
