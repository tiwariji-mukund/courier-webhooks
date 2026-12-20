from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="COURIER_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://courier:courier@localhost:5432/courier"


settings = Settings()
