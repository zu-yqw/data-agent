"""只用于本项目独立模拟库。UTC 存储，上海自然日生成。"""

import os
from pathlib import Path
from datetime import datetime, timedelta
from random import Random
import pymysql
from dotenv import load_dotenv
from sqlalchemy import create_engine, inspect

base = Path(__file__).resolve().parent
load_dotenv(base.parent / ".env")


def seed(c):
    if c.execute("SELECT id FROM batches"):
        return
    rng = Random(42)
    products = [
        ("降噪耳机", "数码", 799),
        ("机械键盘", "数码", 459),
        ("户外背包", "出行", 369),
        ("保温杯", "家居", 159),
        ("阅读灯", "家居", 259),
        ("旅行箱", "出行", 599),
        ("蓝牙音箱", "数码", 399),
        ("人体工学椅", "家居", 1299),
    ]
    c.executemany(
        "INSERT INTO regions VALUES(%s,%s)",
        list(enumerate(["华东", "华北", "华南", "西南", "华中"], 1)),
    )
    c.executemany(
        "INSERT INTO products VALUES(%s,%s,%s,%s)",
        [(i, f"P{i}", name, cat) for i, (name, cat, _) in enumerate(products, 1)],
    )
    orders, items = [], []
    start = datetime(2024, 12, 1)
    for d in range((datetime(2026, 12, 16) - start).days):
        for _ in range(rng.randint(9, 19) + d // 120):
            idx = len(orders) + 1
            when = start + timedelta(days=d, seconds=rng.randrange(86400), hours=-8)
            orders.append((idx, rng.randint(1, 5), when, "paid" if idx % 13 else "cancelled"))
            for pid in rng.sample(range(1, 9), rng.randint(1, 3)):
                price = products[pid - 1][2]
                qty = rng.randint(1, 3)
                items.append(
                    (
                        len(items) + 1,
                        idx,
                        pid,
                        qty,
                        qty * price * rng.randint(80, 100) / 100,
                        price * (50 + pid * 3) / 100,
                    )
                )
    # 单独的边界夹具，验证并列、一单多品和月初本地零点
    orders.extend(
        [
            (90001, 1, datetime(2023, 12, 31, 16), "paid"),
            (90002, 2, datetime(2024, 1, 1), "cancelled"),
        ]
    )
    items.extend(
        [
            (90001, 90001, 1, 1, 100, 50),
            (90002, 90001, 2, 1, 100, 60),
            (90003, 90002, 3, 1, 900, 20),
        ]
    )
    c.executemany("INSERT INTO orders VALUES(%s,%s,%s,%s)", orders)
    c.executemany("INSERT INTO order_items VALUES(%s,%s,%s,%s,%s,%s)", items)
    c.execute("INSERT INTO batches VALUES ('sim-42-v1','2024-12-01','2026-12-15','[]')")
    print("模拟订单与明细", len(orders), len(items))


def main():
    db = pymysql.connect(
        host=os.getenv("DB_HOST", "127.0.0.1"),
        port=int(os.getenv("DB_PORT", "33316")),
        user="root",
        password=os.environ["MYSQL_ROOT_PASSWORD"],
    )
    with db, db.cursor() as c:
        for name in ["commerce_demo", "dataagent_app"]:
            c.execute(f"CREATE DATABASE IF NOT EXISTS {name} CHARACTER SET utf8mb4")
        c.execute("USE commerce_demo")
        c.execute("CREATE USER IF NOT EXISTS 'da_view'@'localhost' ACCOUNT LOCK")
        for name, key in [("da_reader", "READER_PASSWORD"), ("da_app", "APP_PASSWORD")]:
            c.execute(
                f"CREATE USER IF NOT EXISTS '{name}'@'%%' IDENTIFIED BY %s", (os.environ[key],)
            )
        for stmt in (base / "schema.sql").read_text(encoding="utf8").split(";"):
            if stmt.strip():
                c.execute(stmt)
        for table in ["regions", "products", "orders", "order_items", "batches"]:
            c.execute(f"GRANT SELECT ON commerce_demo.{table} TO 'da_view'@'localhost'")
        for view in ["v_sales_lines", "v_coverage"]:
            c.execute(f"GRANT SELECT ON commerce_demo.{view} TO 'da_reader'@'%'")
        c.execute("GRANT SELECT,INSERT,UPDATE,DELETE ON dataagent_app.* TO 'da_app'@'%'")
        # 已有卷不自动回收授权或覆盖密码。发现读账号多余权限时阻止新服务启动。
        c.execute("SHOW GRANTS FOR 'da_reader'@'%'")
        expected = {
            "GRANT USAGE ON *.*",
            "GRANT SELECT ON commerce_demo.v_sales_lines",
            "GRANT SELECT ON commerce_demo.v_coverage",
        }
        grants = [row[0].replace("`", "") for row in c.fetchall()]
        if {g.split(" TO ")[0] for g in grants} != expected or any("WITH GRANT OPTION" in g for g in grants):
            raise RuntimeError("查询账号授权与演示视图不一致，请先核查已有卷")
        seed(c)
        db.commit()
        engine = create_engine("mysql+pymysql://", creator=lambda: db, pool_reset_on_return=None)
        inspector = inspect(engine)
        for table in ("orders", "order_items"):
            print(
                table,
                [
                    (k["constrained_columns"], k["referred_table"])
                    for k in inspector.get_foreign_keys(table)
                ],
            )


if __name__ == "__main__":
    main()
