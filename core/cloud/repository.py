"""Cloud (Supabase Postgres) repository.

Mirrors core/repository.py's API so it can be swapped in via core/datastore.py
after login. Row-level security scopes every query to the logged-in user; we
also set user_id explicitly on insert to satisfy the RLS check constraint.

Returns lightweight dataclasses with the same attribute names the UI expects.
"""
import functools
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import List, Optional
from urllib.parse import urlparse

import httpx

from ..currency import normalize_currency
from ..naming import name_sort_key
from .auth import current_user_id
from .client import get_client


# HTTP statuses worth retrying: the server/gateway is momentarily unavailable or
# rate-limiting, not a client mistake. 5xx incl. Cloudflare 52x, plus 429.
_TRANSIENT_STATUSES = {429, 500, 502, 503, 504, 520, 521, 522, 523, 524}
_TRANSIENT_KEYWORDS = ("timeout", "gateway", "temporarily", "try again",
                       "server disconnected", "connection")
_RETRIES = 4


def _is_transient(exc: Exception) -> bool:
    """True for errors that a retry might fix — dropped connections and gateway/
    timeout/rate-limit responses — but NOT genuine client errors (4xx, RLS, etc.)."""
    if isinstance(exc, httpx.TransportError):
        return True
    code = getattr(exc, "code", None)
    try:
        if int(code) in _TRANSIENT_STATUSES:
            return True
    except (TypeError, ValueError):
        pass
    message = (getattr(exc, "message", "") or str(exc)).lower()
    return any(word in message for word in _TRANSIENT_KEYWORDS)


def _resilient(func):
    """Retry a Supabase call on transient errors: dropped HTTP/2 keep-alive
    connections ("Server disconnected") and gateway/timeout/rate-limit responses
    (e.g. a 504 Gateway Timeout comes back as an APIError, not a TransportError).
    Genuine client errors are re-raised immediately."""
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        last_error = None
        for attempt in range(_RETRIES):
            try:
                return func(*args, **kwargs)
            except Exception as exc:
                if not _is_transient(exc):
                    raise
                last_error = exc
                if attempt + 1 < _RETRIES:
                    time.sleep(0.5 * (attempt + 1))  # 0.5s, 1s, 1.5s backoff
        raise last_error
    return wrapper


@dataclass
class CloudProduct:
    id: int
    url: str
    retailer: str
    name: Optional[str]
    currency: str
    image_url: Optional[str]
    last_price: Optional[float]
    last_stock: Optional[str]
    prev_price: Optional[float]
    prev_stock: Optional[str]
    price_changed: bool
    stock_changed: bool
    position: int
    created_at: Optional[datetime]
    last_checked: Optional[datetime]
    target_price: Optional[float] = None
    deleted_at: Optional[datetime] = None
    last_scrape_ok: Optional[bool] = None
    last_error: Optional[str] = None


@dataclass
class CloudHistory:
    id: int
    product_id: int
    price: Optional[float]
    stock: Optional[str]
    captured_at: Optional[datetime]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_dt(value) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _retailer_from_url(url: str) -> str:
    host = urlparse(url).netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    if "amazon." in host:
        return "amazon"
    return host or "unknown"


def _canonical_url(url: str) -> str:
    """Compare-friendly URL (no scheme/www/query/trailing slash) for matching a
    re-added URL to a previously soft-deleted product."""
    parsed = urlparse(url or "")
    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    return f"{host}{parsed.path.rstrip('/')}"


def _to_product(row: dict) -> CloudProduct:
    return CloudProduct(
        id=row["id"],
        url=row["url"],
        retailer=row.get("retailer") or "",
        name=row.get("name"),
        currency=row.get("currency") or "",
        image_url=row.get("image_url"),
        last_price=row.get("last_price"),
        last_stock=row.get("last_stock"),
        prev_price=row.get("prev_price"),
        prev_stock=row.get("prev_stock"),
        price_changed=bool(row.get("price_changed")),
        stock_changed=bool(row.get("stock_changed")),
        position=row.get("position") or 0,
        created_at=_parse_dt(row.get("created_at")),
        last_checked=_parse_dt(row.get("last_checked")),
        target_price=row.get("target_price"),
        deleted_at=_parse_dt(row.get("deleted_at")),
        last_scrape_ok=row.get("last_scrape_ok"),
        last_error=row.get("last_error"),
    )


def _to_history(row: dict) -> CloudHistory:
    return CloudHistory(
        id=row["id"],
        product_id=row["product_id"],
        price=row.get("price"),
        stock=row.get("stock"),
        captured_at=_parse_dt(row.get("captured_at")),
    )


def _next_position(client) -> int:
    rows = client.table("products").select("position").order(
        "position", desc=True
    ).limit(1).execute().data
    return (rows[0]["position"] + 1) if rows and rows[0].get("position") is not None else 1


@_resilient
def add_product(url, name=None, price=None, currency="", stock=None,
                retailer=None, user_id=None, image_url=None) -> CloudProduct:
    client = get_client()
    # Revive a previously-removed (soft-deleted) product with the same URL so its
    # price history comes back, instead of inserting a fresh row.
    target = _canonical_url(url)
    deleted = client.table("products").select("*").not_.is_("deleted_at", "null").execute().data
    revived = next((r for r in deleted if _canonical_url(r.get("url", "")) == target), None)
    if revived is not None:
        updates = {
            "deleted_at": None,
            "url": url,
            "retailer": retailer or _retailer_from_url(url),
            "currency": normalize_currency(currency),
            "position": _next_position(client),
        }
        if name is not None:
            updates["name"] = name
        if price is not None:
            updates["last_price"] = price
        if stock is not None:
            updates["last_stock"] = stock
        if image_url:
            updates["image_url"] = image_url
        if price is not None or stock is not None:
            updates["last_checked"] = _now_iso()
        row = client.table("products").update(updates).eq("id", revived["id"]).execute().data[0]
        if price is not None or stock is not None:
            client.table("price_history").insert(
                {"product_id": row["id"], "price": price, "stock": stock}
            ).execute()
        product = _to_product(row)
        product.revived = True
        return product

    payload = {
        "user_id": user_id or current_user_id(),
        "url": url,
        "retailer": retailer or _retailer_from_url(url),
        "name": name,
        "currency": normalize_currency(currency),
        "image_url": image_url,
        "last_price": price,
        "last_stock": stock,
        "position": _next_position(client),
        "last_checked": _now_iso() if (price is not None or stock is not None) else None,
    }
    row = client.table("products").insert(payload).execute().data[0]
    if price is not None or stock is not None:
        client.table("price_history").insert(
            {"product_id": row["id"], "price": price, "stock": stock}
        ).execute()
    product = _to_product(row)
    product.revived = False
    return product


@_resilient
def list_products(user_id=None) -> List[CloudProduct]:
    # RLS already restricts to the current user; hide soft-deleted products.
    rows = (
        get_client().table("products").select("*")
        .is_("deleted_at", "null")
        .order("position").order("created_at").execute().data
    )
    return [_to_product(r) for r in rows]


@_resilient
def reorder_products(ordered_ids: List[int]) -> None:
    """Persist a new manual order, writing only the rows whose position changes.
    The products keep sharing the position values they already have, so swapping
    two neighbors is two updates however long the list is."""
    client = get_client()
    rows = client.table("products").select("id,position").is_(
        "deleted_at", "null"
    ).execute().data
    current = {r["id"]: r["position"] for r in rows}
    slots = sorted({current[pid] for pid in ordered_ids if pid in current})
    if len(slots) != len(ordered_ids):  # shared or unknown positions: renumber
        slots = range(len(ordered_ids))
    for position, product_id in zip(slots, ordered_ids):
        if current.get(product_id) != position:
            client.table("products").update({"position": position}).eq("id", product_id).execute()


@_resilient
def get_product(product_id) -> Optional[CloudProduct]:
    rows = get_client().table("products").select("*").eq("id", product_id).limit(1).execute().data
    return _to_product(rows[0]) if rows else None


_UNSET = object()  # sentinel: "argument not provided" (vs. None = clear the value)


@_resilient
def update_product(product_id, name=None, url=None, target_price=_UNSET) -> Optional[CloudProduct]:
    updates = {}
    if name is not None:
        updates["name"] = name
    if url is not None:
        updates["url"] = url
        updates["retailer"] = _retailer_from_url(url)
    if target_price is not _UNSET:
        updates["target_price"] = target_price  # float to set, None to clear
    if not updates:
        return get_product(product_id)
    rows = get_client().table("products").update(updates).eq("id", product_id).execute().data
    return _to_product(rows[0]) if rows else None


@_resilient
def delete_product(product_id) -> bool:
    """Soft delete: keep the row + price history so re-adding revives it. Also
    drop it from the cart and any groups (current collections, not history)."""
    client = get_client()
    rows = client.table("products").update(
        {"deleted_at": _now_iso()}
    ).eq("id", product_id).execute().data
    if rows:
        client.table("cart_items").delete().eq("product_id", product_id).execute()
        client.table("group_members").delete().eq("product_id", product_id).execute()
    return bool(rows)


@_resilient
def apply_scrape_result(product_id, name=None, price=None, currency=None,
                        stock=None, image_url=None, current=None) -> Optional[CloudProduct]:
    """`current` is the product as just read by the caller; saves reading it again."""
    client = get_client()
    if current is None:
        current = get_product(product_id)
        if current is None:
            return None

    price_changed = (price is not None and current.last_price is not None
                     and price != current.last_price)
    stock_changed = (stock is not None and current.last_stock is not None
                     and stock != current.last_stock)

    updates = {
        "price_changed": price_changed,
        "stock_changed": stock_changed,
        "last_checked": _now_iso(),
    }
    if price_changed:
        updates["prev_price"] = current.last_price
    if stock_changed:
        updates["prev_stock"] = current.last_stock
    if name:
        updates["name"] = name
    if currency is not None:
        updates["currency"] = normalize_currency(currency)
    if price is not None:
        updates["last_price"] = price
    if stock is not None:
        updates["last_stock"] = stock
    if image_url:
        updates["image_url"] = image_url
    updates["last_scrape_ok"] = True   # reaching here means the scrape succeeded
    updates["last_error"] = None

    updated = client.table("products").update(updates).eq("id", product_id).execute().data
    return _to_product(updated[0]) if updated else None


@_resilient
def set_scrape_status(product_id, ok, error=None) -> Optional[CloudProduct]:
    """Record the outcome of the last scrape (apply_scrape_result records success)."""
    updates = {"last_scrape_ok": ok, "last_error": (error or None) if not ok else None}
    rows = get_client().table("products").update(updates).eq("id", product_id).execute().data
    return _to_product(rows[0]) if rows else None


@_resilient
def record_price_snapshot(product_id, price=None, stock=None) -> Optional[CloudHistory]:
    rows = get_client().table("price_history").insert(
        {"product_id": product_id, "price": price, "stock": stock}
    ).execute().data
    return _to_history(rows[0]) if rows else None


def record_price_snapshots(products) -> None:
    """One history point per product (its latest price / stock), sent in bulk."""
    rows = [{"product_id": p.id, "price": p.last_price, "stock": p.last_stock}
            for p in products]
    for start in range(0, len(rows), 500):
        _insert_history(rows[start:start + 500])


@_resilient  # per chunk, so a retry never re-inserts the chunks already saved
def _insert_history(rows) -> None:
    get_client().table("price_history").insert(rows).execute()


@_resilient
def get_price_history(product_id, since=None) -> List[CloudHistory]:
    """One product's history, oldest first. Paginated because Supabase caps a
    single response at 1000 rows — a long history (hourly snapshots over months)
    exceeds that, which would otherwise return only the OLDEST 1000 points and
    drop every recent price from the graph."""
    client = get_client()
    result: List[CloudHistory] = []
    size, start = 1000, 0
    while True:
        query = client.table("price_history").select("*").eq("product_id", product_id)
        if since is not None:
            query = query.gte("captured_at", since.isoformat())
        rows = query.order("captured_at").range(start, start + size - 1).execute().data
        result.extend(_to_history(r) for r in rows)
        if len(rows) < size:
            break
        start += size
    return result


@_resilient
def recent_history(since) -> dict:
    """All price points since `since`, grouped by product id (RLS scopes to the
    user). Used to compute price trends (Phase 37). Paginated, because Supabase
    caps a single response at 1000 rows — a week of snapshots easily exceeds it,
    which would otherwise leave most products with too few points."""
    client = get_client()
    result: dict = {}
    size, start = 1000, 0
    while True:
        rows = (
            client.table("price_history").select("product_id,price,captured_at")
            .gte("captured_at", since.isoformat())
            .order("captured_at")
            .range(start, start + size - 1)
            .execute().data
        )
        for r in rows:
            result.setdefault(r["product_id"], []).append(
                (_parse_dt(r.get("captured_at")), r.get("price"))
            )
        if len(rows) < size:
            break
        start += size
    return result


@_resilient
def prices_at(cutoffs: dict) -> dict:
    """Each product's price as of each cutoff (the latest point at or before it),
    e.g. {'1w': {product_id: price}, …}. Products with no point that old are
    absent. One RPC (`public.prices_at`, see supabase/schema.sql) that uses the
    (product_id, captured_at) index — instead of downloading months of history.
    Paginated in case products × cutoffs exceeds the 1000-row response cap."""
    keys = list(cutoffs)
    if not keys:
        return {}
    payload = {"cutoffs": [cutoffs[k].isoformat() for k in keys]}
    client = get_client()
    result: dict = {k: {} for k in keys}
    size, start = 1000, 0
    while True:
        rows = (
            client.rpc("prices_at", payload)
            .range(start, start + size - 1)
            .execute().data
        ) or []
        for r in rows:
            idx = int(r["idx"]) - 1  # 1-based ordinality of the cutoff
            if 0 <= idx < len(keys) and r.get("price") is not None:
                result[keys[idx]][r["product_id"]] = float(r["price"])
        if len(rows) < size:
            break
        start += size
    return result


@_resilient
def first_prices() -> dict:
    """Each product's oldest priced history point: {product_id: (captured_at, price)}.
    Lets the Change column fall back to "since tracking began" for products
    younger than the selected period. One request: each product row embeds just
    its first history point (PostgREST orders + limits the embedded rows, using
    the (product_id, captured_at) index) — no new SQL function needed."""
    client = get_client()
    result: dict = {}
    size, start = 1000, 0
    while True:
        rows = (
            client.table("products")
            .select("id,price_history(price,captured_at)")
            .is_("deleted_at", "null")
            .filter("price_history.price", "not.is", "null")
            .order("captured_at", foreign_table="price_history")
            .limit(1, foreign_table="price_history")
            .order("id")
            .range(start, start + size - 1)
            .execute().data
        ) or []
        for r in rows:
            points = r.get("price_history") or []
            if points and points[0].get("price") is not None:
                result[r["id"]] = (_parse_dt(points[0].get("captured_at")),
                                   float(points[0]["price"]))
        if len(rows) < size:
            break
        start += size
    return result


# --- groups (Phase 34) ----------------------------------------------------

@dataclass
class CloudGroup:
    id: int
    name: str
    member_count: int = 0


@_resilient
def create_group(name, user_id=None) -> CloudGroup:
    row = get_client().table("groups").insert(
        {"user_id": user_id or current_user_id(), "name": name}
    ).execute().data[0]
    return CloudGroup(id=row["id"], name=row["name"], member_count=0)


def list_groups(user_id=None) -> List[CloudGroup]:
    """All groups with their member counts, in alphabetical order."""
    groups, members = group_memberships()
    counts = Counter(gid for group_ids in members.values() for gid in group_ids)
    return [CloudGroup(id=gid, name=name, member_count=counts[gid]) for gid, name in groups]


@_resilient
def rename_group(group_id, name) -> Optional[CloudGroup]:
    rows = get_client().table("groups").update({"name": name}).eq("id", group_id).execute().data
    return CloudGroup(id=rows[0]["id"], name=rows[0]["name"]) if rows else None


@_resilient
def delete_group(group_id) -> bool:
    rows = get_client().table("groups").delete().eq("id", group_id).execute().data
    return bool(rows)


@_resilient
def add_to_group(group_id, product_id) -> bool:
    client = get_client()
    existing = client.table("group_members").select("id").eq(
        "group_id", group_id
    ).eq("product_id", product_id).execute().data
    if existing:
        return False
    client.table("group_members").insert(
        {"group_id": group_id, "product_id": product_id}
    ).execute()
    return True


@_resilient
def remove_from_group(group_id, product_id) -> bool:
    rows = get_client().table("group_members").delete().eq(
        "group_id", group_id
    ).eq("product_id", product_id).execute().data
    return bool(rows)


@_resilient
def group_members(group_id) -> List[CloudProduct]:
    client = get_client()
    member_rows = client.table("group_members").select("product_id").eq(
        "group_id", group_id
    ).execute().data
    ids = [m["product_id"] for m in member_rows]
    if not ids:
        return []
    rows = (client.table("products").select("*").in_("id", ids)
            .is_("deleted_at", "null").order("position").execute().data)
    return [_to_product(r) for r in rows]


@_resilient
def groups_for_product(product_id) -> List[CloudGroup]:
    client = get_client()
    member_rows = client.table("group_members").select("group_id").eq(
        "product_id", product_id
    ).execute().data
    ids = [m["group_id"] for m in member_rows]
    if not ids:
        return []
    rows = client.table("groups").select("*").in_("id", ids).order("created_at").execute().data
    return [CloudGroup(id=r["id"], name=r["name"]) for r in rows]


@_resilient
def group_memberships() -> tuple:
    """([(group id, name), …], {product_id: [group id, …]}), both in alphabetical
    order of the group names. Two requests (groups + memberships; RLS scopes both
    to the user), however many groups there are."""
    client = get_client()
    rows = client.table("groups").select("id,name").execute().data or []
    groups = sorted(((r["id"], r["name"]) for r in rows), key=lambda g: name_sort_key(g[1]))
    order = {gid: i for i, (gid, _name) in enumerate(groups)}
    pairs = []
    size, start = 1000, 0
    while True:
        rows = (client.table("group_members").select("group_id,product_id")
                .order("id").range(start, start + size - 1).execute().data) or []
        pairs.extend(rows)
        if len(rows) < size:
            break
        start += size
    result: dict = {}
    for r in sorted((r for r in pairs if r["group_id"] in order),
                    key=lambda r: order[r["group_id"]]):
        result.setdefault(r["product_id"], []).append(r["group_id"])
    return groups, result


# --- shopping cart (Phase 38) ---------------------------------------------

@_resilient
def add_to_cart(product_id, quantity=1, user_id=None) -> bool:
    client = get_client()
    existing = client.table("cart_items").select("id").eq("product_id", product_id).execute().data
    if existing:
        return False
    client.table("cart_items").insert(
        {"user_id": user_id or current_user_id(),
         "product_id": product_id, "quantity": max(1, quantity)}
    ).execute()
    return True


@_resilient
def set_cart_quantity(product_id, quantity) -> bool:
    client = get_client()
    if quantity <= 0:
        rows = client.table("cart_items").delete().eq("product_id", product_id).execute().data
        return bool(rows)
    rows = client.table("cart_items").update(
        {"quantity": quantity}
    ).eq("product_id", product_id).execute().data
    return bool(rows)


@_resilient
def remove_from_cart(product_id) -> bool:
    rows = get_client().table("cart_items").delete().eq("product_id", product_id).execute().data
    return bool(rows)


@_resilient
def clear_cart() -> None:
    client = get_client()
    ids = [r["product_id"] for r in client.table("cart_items").select("product_id").execute().data]
    if ids:
        client.table("cart_items").delete().in_("product_id", ids).execute()


@_resilient
def cart_products() -> List[CloudProduct]:
    client = get_client()
    rows = client.table("cart_items").select("product_id,quantity").execute().data
    qty = {r["product_id"]: r["quantity"] for r in rows}
    if not qty:
        return []
    prows = (client.table("products").select("*").in_("id", list(qty))
             .is_("deleted_at", "null").order("position").execute().data)
    products = []
    for r in prows:
        product = _to_product(r)
        product.quantity = qty.get(r["id"], 1)
        products.append(product)
    return products


@_resilient
def cart_product_ids() -> set:
    client = get_client()
    rows = client.table("cart_items").select("product_id").execute().data
    ids = [r["product_id"] for r in rows]
    if not ids:
        return set()
    # Only count products that still exist (not soft-deleted).
    active = (client.table("products").select("id").in_("id", ids)
              .is_("deleted_at", "null").execute().data)
    return {r["id"] for r in active}


@_resilient
def is_in_cart(product_id) -> bool:
    return bool(get_client().table("cart_items").select("id").eq(
        "product_id", product_id
    ).limit(1).execute().data)


@_resilient
def cart_count() -> int:
    return len(cart_product_ids())
