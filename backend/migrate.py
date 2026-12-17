"""仅初始化任务持有管理员凭据。"""

import os
from alembic.config import Config
from alembic import command
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from app.config import settings
from app.history import User, hasher
from dotenv import load_dotenv

load_dotenv("../.env")


def main():
    admin = create_engine(
        settings.url(False).set(username="root", password=os.environ["MYSQL_ROOT_PASSWORD"]),
        hide_parameters=True,
    )
    cfg = Config()
    cfg.set_main_option("script_location", "migrations")
    with admin.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")
    with Session(admin) as s, s.begin():
        if not s.get(User, "admin"):
            s.add(
                User(
                    name="admin",
                    password_hash=hasher.hash(settings.demo_password.get_secret_value()),
                )
            )


if __name__ == "__main__":
    main()
