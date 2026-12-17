"""仅首次生成本机演示凭据。"""
from pathlib import Path
from secrets import token_hex

with Path(".env").open("x", encoding="utf-8") as output:
    for key in ("MYSQL_ROOT_PASSWORD","READER_PASSWORD","APP_PASSWORD","DEMO_PASSWORD"):
        print(f"{key}={token_hex(16)}",file=output)
    print("MODEL_MODE=demo\nMODEL_API_KEY=\nMODEL_NAME=\nMODEL_URL=\nDB_PORT=43318\nWEB_PORT=18088", file=output)
