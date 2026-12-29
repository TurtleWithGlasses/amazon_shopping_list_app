"""The local database (old versions, currency) and the notification log."""
import sqlite3

from sqlalchemy import create_engine, inspect

from core import db as core_db
from core import repository as repo
from core.models import Base
from services.notification_log import NotificationLog


def test_first_version_of_the_database_is_upgraded(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE products (id INTEGER PRIMARY KEY, url VARCHAR NOT NULL, "
                "name VARCHAR, last_price FLOAT, created_at DATETIME NOT NULL)")
    old.execute("CREATE TABLE groups (id INTEGER PRIMARY KEY, name VARCHAR NOT NULL)")
    old.execute("INSERT INTO products VALUES (1, 'https://a/1', 'Old', 5, '2025-01-01 00:00:00')")
    old.commit()
    old.close()
    engine = create_engine(f"sqlite:///{path}", future=True)
    monkeypatch.setattr(core_db, "_engine", engine)
    monkeypatch.setattr(core_db, "_SessionFactory", None)
    core_db.init_db()
    core_db.init_db()  # and nothing left to do the second time

    found = inspect(engine)
    for table in Base.metadata.sorted_tables:
        assert {c["name"] for c in found.get_columns(table.name)} >= {c.name for c in table.columns}
    [product] = repo.list_products()
    assert (product.name, product.last_price, product.position, product.currency,
            product.price_changed) == ("Old", 5, 0, "", False)
    repo.add_product("https://a/2", "New", 1.0, "TL", "In stock")
    assert [p.name for p in repo.list_products()] == ["Old", "New"]
    engine.dispose()


def test_scrape_without_price_keeps_the_currency(app):
    core_db.init_db()
    product = repo.add_product("https://a/currency", "P", 5.0, "TRY", "In stock")
    after = repo.apply_scrape_result(product.id, name="P", price=None, currency="", stock="Out of stock")
    assert (after.currency, after.last_price) == ("TL", 5.0)
    assert repo.apply_scrape_result(product.id, price=6.0, currency="EUR").currency == "€"
    repo.delete_product(product.id)


def test_notification_log(tmp_path):
    path = tmp_path / "log" / "n.json"
    log = NotificationLog(path)
    log.add([{"name": str(i)} for i in range(205)])
    assert len(log.all()) == 200 and log.all()[0]["name"] == "204"
    assert log.unread_count() == 200
    log.mark_all_read()
    again = NotificationLog(path)
    assert again.unread_count() == 0 and len(again.all()) == 200
    path.write_text("broken", encoding="utf-8")
    assert NotificationLog(path).all() == []
