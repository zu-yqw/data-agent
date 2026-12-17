from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class Settings(BaseSettings):
    model_mode: Literal["demo", "live"] = "demo"
    model_name: str = ""
    model_url: str = ""
    model_api_key: SecretStr = SecretStr("")
    model_config = SettingsConfigDict(env_file=("../.env", ".env"), extra="ignore")
    db_host: str = "127.0.0.1"
    db_port: int = 33316
    reader_password: SecretStr
    app_password: SecretStr
    demo_password: SecretStr = SecretStr("")

    def url(self, reader: bool = True) -> URL:
        user, password, db = (
            ("da_reader", self.reader_password, "commerce_demo")
            if reader
            else ("da_app", self.app_password, "dataagent_app")
        )
        return URL.create(
            "mysql+pymysql", user, password.get_secret_value(), self.db_host, self.db_port, db
        )


settings = Settings()
