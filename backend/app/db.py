from sqlalchemy import create_engine

from app.config import settings

business = create_engine(
    settings.url(),
    pool_pre_ping=True,
    pool_timeout=3,
    pool_size=5,
    max_overflow=2,
    hide_parameters=True,
    connect_args={
        "connect_timeout": 3,
        "read_timeout": 7,
        "init_command": "SET SESSION max_execution_time=5000",
    },
)
