from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, unquote, urlparse
import base64
import hashlib
import hmac
import json
import mimetypes
import secrets
import threading
import time
import urllib.error
import urllib.request
import uuid


ROOT = Path(__file__).resolve().parent
PUBLIC = ROOT / "public"
DATA = ROOT / "data"
CONFIG_FILE = DATA / "config.json"
TOKEN_FILE = DATA / "tokens.json"
SYNC_FILE = DATA / "sync.json"
INVENTORY_FILE = DATA / "inventory.json"
WAREHOUSE_FILE = DATA / "warehouse.json"
RECEIPTS_FILE = DATA / "receipts.json"
MOVEMENTS_FILE = DATA / "movements.json"
AUTH_FILE = DATA / "auth.json"
SESSIONS_FILE = DATA / "sessions.json"
ORDERS_FILE = DATA / "orders.json"
SHIPPING_FILE = DATA / "shipping.json"
LABELS_DIR = DATA / "labels"

JSON_MEDIA = "application/vnd.allegro.public.v1+json"
SCOPES = "allegro:api:sale:offers:read allegro:api:sale:offers:write allegro:api:orders:read allegro:api:shipments:read allegro:api:shipments:write"
SESSION_COOKIE = "magazyn_session"
SESSION_TTL_SECONDS = 12 * 60 * 60
PASSWORD_ITERATIONS = 310_000
LOGIN_WINDOW_SECONDS = 15 * 60
LOGIN_MAX_FAILURES = 8
LOGIN_ATTEMPTS = {}
STOCK_MONITOR_INTERVAL_SECONDS = 60
STOCK_MONITOR_STOP = threading.Event()
CLEARABLE_DATA = {
    "warehouse": [WAREHOUSE_FILE, RECEIPTS_FILE, MOVEMENTS_FILE],
    "orders": [ORDERS_FILE],
    "allegro_cache": [INVENTORY_FILE, SYNC_FILE],
    "allegro_tokens": [TOKEN_FILE, SYNC_FILE],
}

ENVIRONMENTS = {
    "production": {
        "auth": "https://allegro.pl",
        "api": "https://api.allegro.pl",
    },
    "sandbox": {
        "auth": "https://allegro.pl.allegrosandbox.pl",
        "api": "https://api.allegro.pl.allegrosandbox.pl",
    },
}


def ensure_data_dir():
    DATA.mkdir(exist_ok=True)


def read_json(path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return default


def write_json(path, payload):
    ensure_data_dir()
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def as_int(value, default=0):
    try:
        if value is None or value == "":
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def read_inventory():
    payload = read_json(INVENTORY_FILE, {"items": {}})
    if not isinstance(payload, dict):
        return {"items": {}}
    payload.setdefault("items", {})
    return payload


def write_inventory(payload):
    write_json(INVENTORY_FILE, payload)


def read_warehouse():
    payload = read_json(WAREHOUSE_FILE, {"items": {}})
    if not isinstance(payload, dict):
        return {"items": {}}
    payload.setdefault("items", {})
    return payload


def write_warehouse(payload):
    write_json(WAREHOUSE_FILE, payload)


def read_receipts():
    payload = read_json(RECEIPTS_FILE, {"receipts": []})
    if not isinstance(payload, dict):
        return {"receipts": []}
    payload.setdefault("receipts", [])
    return payload


def write_receipts(payload):
    write_json(RECEIPTS_FILE, payload)


def read_movements():
    payload = read_json(MOVEMENTS_FILE, {"movements": []})
    if not isinstance(payload, dict):
        return {"movements": []}
    payload.setdefault("movements", [])
    return payload


def write_movements(payload):
    write_json(MOVEMENTS_FILE, payload)


def read_orders():
    payload = read_json(ORDERS_FILE, {"orders": []})
    if not isinstance(payload, dict):
        return {"orders": []}
    payload.setdefault("orders", [])
    return payload


def write_orders(payload):
    write_json(ORDERS_FILE, payload)


def read_shipping():
    payload = read_json(SHIPPING_FILE, {"sender": {}, "package": {}})
    if not isinstance(payload, dict):
        return {"sender": {}, "package": {}}
    payload.setdefault("sender", {})
    payload.setdefault("package", {})
    return payload


def write_shipping(payload):
    write_json(SHIPPING_FILE, payload)


def add_movement(movement_type, ean, name, quantity, before, after, source="manual"):
    movements = read_movements()
    movement = {
        "id": str(uuid.uuid4()),
        "created_at": int(time.time()),
        "type": movement_type,
        "ean": str(ean),
        "name": name,
        "quantity": quantity,
        "before": before,
        "after": after,
        "source": source,
    }
    movements["movements"].append(movement)
    movements["movements"] = movements["movements"][-2000:]
    write_movements(movements)
    return movement


def product_movements(ean):
    ean = str(ean)
    rows = [row for row in read_movements().get("movements", []) if str(row.get("ean")) == ean]
    rows.sort(key=lambda row: row.get("created_at", 0), reverse=True)
    return rows[:200]


def list_movements(limit=200):
    rows = list(read_movements().get("movements", []))
    rows.sort(key=lambda row: row.get("created_at", 0), reverse=True)
    return rows[:limit]


def warehouse_item(ean, record):
    return {
        "ean": str(ean),
        "name": record.get("name", ""),
        "quantity": as_int(record.get("quantity"), 0),
        "allegro_offer_id": record.get("allegro_offer_id", ""),
        "allegro_stock": record.get("allegro_stock"),
        "allegro_name": record.get("allegro_name", ""),
        "updated_at": record.get("updated_at"),
    }


def upsert_warehouse_product(payload):
    ean = str(payload.get("ean", "")).strip()
    name = str(payload.get("name", "")).strip()
    quantity = payload.get("quantity")
    if not ean:
        raise ApiError(400, {"message": "Podaj EAN produktu."})
    if not name:
        raise ApiError(400, {"message": "Podaj nazwę produktu."})
    if not isinstance(quantity, int) or quantity < 0:
        raise ApiError(400, {"message": "Ilość musi być liczbą całkowitą od 0 w górę."})

    warehouse = read_warehouse()
    record = warehouse["items"].setdefault(ean, {})
    before = as_int(record.get("quantity"), 0)
    record["name"] = name
    record["quantity"] = quantity
    record["updated_at"] = int(time.time())
    write_warehouse(warehouse)
    if before != quantity:
        add_movement("KOREKTA", ean, name, abs(quantity - before), before, quantity, "product-edit")
    return warehouse_item(ean, record)


def list_warehouse(phrase=""):
    phrase = phrase.strip().lower()
    items = []
    for ean, record in read_warehouse().get("items", {}).items():
        item = warehouse_item(ean, record)
        if phrase and phrase not in item["ean"].lower() and phrase not in item["name"].lower():
            continue
        items.append(item)
    items.sort(key=lambda item: item["name"].lower())
    return items


def normalize_ean(value):
    text = "".join(ch for ch in str(value or "") if ch.isdigit())
    if 8 <= len(text) <= 14:
        return text
    return ""


def warehouse_record_by_ean(ean):
    ean = normalize_ean(ean)
    if not ean:
        return None, None
    record = read_warehouse().get("items", {}).get(ean)
    if not record:
        return None, None
    return ean, record


def update_warehouse_quantity(ean, quantity):
    warehouse = read_warehouse()
    record = warehouse["items"].get(str(ean))
    if not record:
        raise ApiError(404, {"message": "Nie znaleziono produktu w magazynie."})
    if not isinstance(quantity, int) or quantity < 0:
        raise ApiError(400, {"message": "Ilość musi być liczbą całkowitą od 0 w górę."})
    before = as_int(record.get("quantity"), 0)
    record["quantity"] = quantity
    record["updated_at"] = int(time.time())
    write_warehouse(warehouse)
    if before != quantity:
        add_movement("KOREKTA", ean, record.get("name", ""), abs(quantity - before), before, quantity, "quantity-edit")
    return warehouse_item(ean, record)


def product_card(ean):
    ean = str(ean).strip()
    warehouse = read_warehouse()
    record = warehouse.get("items", {}).get(ean)
    if not record:
        raise ApiError(404, {"message": "Nie znaleziono produktu w magazynie."})

    item = warehouse_item(ean, record)
    offer_id = str(record.get("allegro_offer_id", "")).strip()
    allegro = None
    if offer_id:
        allegro = {
            "offer_id": offer_id,
            "stock": record.get("allegro_stock"),
            "name": record.get("allegro_name", ""),
            "error": None,
        }
        try:
            current = fetch_offer_stock(offer_id)
            allegro["stock"] = current.get("allegro_stock", current.get("stock"))
            record["allegro_stock"] = allegro["stock"]
            record["updated_at"] = int(time.time())
            write_warehouse(warehouse)
        except ApiError as error:
            allegro["error"] = error.payload

    return {
        "item": item,
        "allegro": allegro,
        "free_stock": as_int(record.get("quantity"), 0) - as_int((allegro or {}).get("stock"), 0),
        "movements": product_movements(ean),
    }


def link_allegro_offer(payload):
    ean = str(payload.get("ean", "")).strip()
    offer_id = str(payload.get("offer_id", "")).strip()
    warehouse = read_warehouse()
    record = warehouse.get("items", {}).get(ean)
    if not record:
        raise ApiError(404, {"message": "Nie znaleziono produktu w magazynie."})

    record["allegro_offer_id"] = offer_id
    record["updated_at"] = int(time.time())
    if offer_id:
        try:
            current = fetch_offer_stock(offer_id)
            record["allegro_stock"] = current.get("allegro_stock", current.get("stock"))
        except ApiError:
            record["allegro_stock"] = record.get("allegro_stock")
    else:
        record.pop("allegro_stock", None)
        record.pop("allegro_name", None)
    write_warehouse(warehouse)
    return product_card(ean)


def receive_warehouse_items(payload):
    rows = payload.get("items", [])
    if not isinstance(rows, list) or not rows:
        raise ApiError(400, {"message": "Brak pozycji przyjęcia."})

    warehouse = read_warehouse()
    accepted = []
    for row in rows:
        ean = str(row.get("ean", "")).strip()
        name = str(row.get("name", "")).strip()
        quantity = row.get("quantity")
        if not ean:
            raise ApiError(400, {"message": "Pozycja przyjęcia nie ma EAN."})
        if not isinstance(quantity, int) or quantity <= 0:
            raise ApiError(400, {"message": f"Niepoprawna ilość dla EAN {ean}."})

        record = warehouse["items"].setdefault(ean, {})
        if not name:
            name = str(record.get("name", "")).strip()
        if not name:
            raise ApiError(400, {"message": f"Nowy produkt {ean} wymaga nazwy."})

        before = as_int(record.get("quantity"), 0)
        after = before + quantity
        record["name"] = name
        record["quantity"] = after
        record["updated_at"] = int(time.time())
        add_movement("PRZYJĘCIE", ean, name, quantity, before, after, "receipt")
        accepted.append({
            "ean": ean,
            "name": name,
            "received": quantity,
            "before": before,
            "after": after,
        })

    write_warehouse(warehouse)

    receipts = read_receipts()
    receipt = {
        "id": str(uuid.uuid4()),
        "created_at": int(time.time()),
        "items": accepted,
    }
    receipts["receipts"].append(receipt)
    receipts["receipts"] = receipts["receipts"][-200:]
    write_receipts(receipts)
    return {"receipt": receipt, "items": [warehouse_item(item["ean"], warehouse["items"][item["ean"]]) for item in accepted]}


def issue_warehouse_item(payload):
    ean = str(payload.get("ean", "")).strip()
    quantity = payload.get("quantity")
    if not ean:
        raise ApiError(400, {"message": "Podaj EAN produktu."})
    if not isinstance(quantity, int) or quantity <= 0:
        raise ApiError(400, {"message": "Ilość wydania musi być liczbą całkowitą większą od 0."})

    warehouse = read_warehouse()
    record = warehouse["items"].get(ean)
    if not record:
        raise ApiError(404, {"message": "Nie znaleziono produktu w magazynie."})
    before = as_int(record.get("quantity"), 0)
    if quantity > before:
        raise ApiError(400, {"message": "Nie możesz wydać więcej sztuk niż jest w magazynie."})

    after = before - quantity
    record["quantity"] = after
    record["updated_at"] = int(time.time())
    write_warehouse(warehouse)
    add_movement("WYDANIE", ean, record.get("name", ""), quantity, before, after, "issue")
    return warehouse_item(ean, record)


def order_status(items):
    ordered = sum(as_int(item.get("ordered_quantity"), 0) for item in items)
    received = sum(as_int(item.get("received_quantity"), 0) for item in items)
    if ordered <= 0:
        return "Puste"
    if received <= 0:
        return "Oczekuje"
    if received < ordered:
        return "Częściowo przyjęte"
    return "Przyjęte"


def normalize_order_item(row):
    ean = str(row.get("ean", "")).strip()
    name = str(row.get("name", "")).strip()
    quantity = row.get("ordered_quantity", row.get("quantity"))
    unit_price = row.get("unit_price", 0)
    if not ean:
        raise ApiError(400, {"message": "Pozycja zamówienia nie ma EAN."})
    if not name:
        raise ApiError(400, {"message": f"Pozycja {ean} nie ma nazwy."})
    if not isinstance(quantity, int) or quantity <= 0:
        raise ApiError(400, {"message": f"Niepoprawna ilość zamówiona dla EAN {ean}."})
    try:
        unit_price = float(unit_price or 0)
    except (TypeError, ValueError):
        unit_price = 0
    return {
        "id": str(uuid.uuid4()),
        "ean": ean,
        "name": name,
        "ordered_quantity": quantity,
        "received_quantity": 0,
        "unit_price": round(max(0, unit_price), 2),
    }


def order_summary(order):
    items = order.get("items", [])
    ordered_units = sum(as_int(item.get("ordered_quantity"), 0) for item in items)
    received_units = sum(as_int(item.get("received_quantity"), 0) for item in items)
    value = order.get("total_value")
    if value is None:
        value = sum(as_int(item.get("ordered_quantity"), 0) * float(item.get("unit_price") or 0) for item in items)
    return {
        **order,
        "status": order_status(items),
        "ordered_units": ordered_units,
        "received_units": received_units,
        "missing_units": max(0, ordered_units - received_units),
        "total_value": round(float(value or 0), 2),
    }


def list_purchase_orders(phrase="", status=""):
    phrase = str(phrase or "").strip().lower()
    status = str(status or "").strip()
    rows = []
    for order in read_orders().get("orders", []):
        item = order_summary(order)
        haystack = " ".join([
            item.get("order_number", ""),
            item.get("supplier", ""),
            item.get("notes", ""),
            " ".join(row.get("ean", "") + " " + row.get("name", "") for row in item.get("items", [])),
        ]).lower()
        if phrase and phrase not in haystack:
            continue
        if status and item.get("status") != status:
            continue
        rows.append(item)
    rows.sort(key=lambda row: row.get("created_at", 0), reverse=True)
    return rows


def get_purchase_order(order_id):
    order_id = str(order_id)
    for order in read_orders().get("orders", []):
        if str(order.get("id")) == order_id:
            return order_summary(order)
    raise ApiError(404, {"message": "Nie znaleziono zamówienia."})


def create_purchase_order(payload):
    order_number = str(payload.get("order_number", "")).strip()
    supplier = str(payload.get("supplier", "")).strip()
    items = payload.get("items", [])
    if not order_number:
        raise ApiError(400, {"message": "Podaj numer zamówienia."})
    if not supplier:
        raise ApiError(400, {"message": "Podaj dostawcę/sklep."})
    if not isinstance(items, list) or not items:
        raise ApiError(400, {"message": "Dodaj przynajmniej jedną pozycję zamówienia."})

    normalized_items = [normalize_order_item(row) for row in items]
    try:
        total_value = float(payload.get("total_value") or 0)
    except (TypeError, ValueError):
        total_value = 0
    if total_value <= 0:
        total_value = sum(item["ordered_quantity"] * item["unit_price"] for item in normalized_items)

    orders = read_orders()
    order = {
        "id": str(uuid.uuid4()),
        "order_number": order_number,
        "supplier": supplier,
        "currency": str(payload.get("currency", "PLN") or "PLN").strip()[:8],
        "total_value": round(max(0, total_value), 2),
        "expected_at": str(payload.get("expected_at", "")).strip(),
        "notes": str(payload.get("notes", "")).strip(),
        "created_at": int(time.time()),
        "updated_at": int(time.time()),
        "items": normalized_items,
    }
    orders["orders"].append(order)
    write_orders(orders)
    return order_summary(order)


def receive_purchase_order(order_id, payload):
    rows = payload.get("items", [])
    if not isinstance(rows, list) or not rows:
        raise ApiError(400, {"message": "Brak pozycji do przyjęcia."})

    orders = read_orders()
    order = None
    for candidate in orders.get("orders", []):
        if str(candidate.get("id")) == str(order_id):
            order = candidate
            break
    if not order:
        raise ApiError(404, {"message": "Nie znaleziono zamówienia."})

    by_id = {str(item.get("id")): item for item in order.get("items", [])}
    receipt_items = []
    for row in rows:
        item_id = str(row.get("item_id", "")).strip()
        quantity = row.get("quantity")
        item = by_id.get(item_id)
        if not item:
            raise ApiError(400, {"message": "Nie znaleziono pozycji zamówienia."})
        if not isinstance(quantity, int) or quantity <= 0:
            raise ApiError(400, {"message": f"Niepoprawna ilość przyjęcia dla EAN {item.get('ean')}."})
        remaining = as_int(item.get("ordered_quantity"), 0) - as_int(item.get("received_quantity"), 0)
        if quantity > remaining:
            raise ApiError(400, {"message": f"Nie możesz przyjąć więcej niż brakuje dla EAN {item.get('ean')}."})
        receipt_items.append({
            "ean": item.get("ean"),
            "name": item.get("name"),
            "quantity": quantity,
            "order_item": item,
        })

    warehouse = read_warehouse()
    accepted = []
    now = int(time.time())
    for row in receipt_items:
        record = warehouse["items"].setdefault(row["ean"], {})
        before = as_int(record.get("quantity"), 0)
        after = before + row["quantity"]
        record["name"] = row["name"]
        record["quantity"] = after
        record["updated_at"] = now
        row["order_item"]["received_quantity"] = as_int(row["order_item"].get("received_quantity"), 0) + row["quantity"]
        add_movement("PRZYJĘCIE", row["ean"], row["name"], row["quantity"], before, after, f"order:{order.get('order_number')}")
        accepted.append({
            "ean": row["ean"],
            "name": row["name"],
            "received": row["quantity"],
            "before": before,
            "after": after,
        })

    write_warehouse(warehouse)
    order["updated_at"] = now
    write_orders(orders)

    receipts = read_receipts()
    receipt = {
        "id": str(uuid.uuid4()),
        "created_at": now,
        "source": "purchase_order",
        "order_id": order.get("id"),
        "order_number": order.get("order_number"),
        "items": accepted,
    }
    receipts["receipts"].append(receipt)
    receipts["receipts"] = receipts["receipts"][-200:]
    write_receipts(receipts)
    return {
        "order": order_summary(order),
        "receipt": receipt,
        "warehouse_items": [warehouse_item(item["ean"], warehouse["items"][item["ean"]]) for item in accepted],
    }


def inventory_record(offer_id):
    inventory = read_inventory()
    return inventory, inventory["items"].setdefault(str(offer_id), {})


def merge_inventory_offer(raw):
    offer = normalize_offer(raw)
    inventory, record = inventory_record(offer["id"])
    allegro_stock = as_int(offer.get("stock"), 0)

    if "total_stock" not in record:
        record["total_stock"] = allegro_stock
    if "last_allegro_stock" not in record:
        record["last_allegro_stock"] = allegro_stock

    record["name"] = offer.get("name", "")
    record["status"] = offer.get("status", "")
    record["allegro_stock"] = allegro_stock
    record["last_allegro_stock"] = allegro_stock
    record["updated_at"] = int(time.time())
    write_inventory(inventory)

    total_stock = max(as_int(record.get("total_stock"), allegro_stock), allegro_stock)
    record["total_stock"] = total_stock
    return {
        **offer,
        "total_stock": total_stock,
        "allegro_stock": allegro_stock,
        "reserved_stock": total_stock - allegro_stock,
        "sku": record.get("sku", ""),
        "local_only": False,
    }


def normalize_offer(raw):
    return {
        "id": str(raw.get("id") or ""),
        "name": raw.get("name") or raw.get("title") or "",
        "status": (raw.get("publication") or {}).get("status") or raw.get("status") or "",
        "stock": ((raw.get("stock") or {}).get("available")
                  if isinstance(raw.get("stock"), dict)
                  else raw.get("stock", "")),
    }


def values_from_any(value):
    if value is None:
        return []
    if isinstance(value, list):
        result = []
        for item in value:
            result.extend(values_from_any(item))
        return result
    if isinstance(value, dict):
        result = []
        for key in ("value", "values", "displayValue", "displayValues"):
            result.extend(values_from_any(value.get(key)))
        return result
    return [str(value)]


def extract_offer_eans(payload):
    found = []

    def add(value):
        ean = normalize_ean(value)
        if ean and ean not in found:
            found.append(ean)

    def walk(value, parent_key=""):
        if isinstance(value, dict):
            lower_parent = parent_key.lower()
            for key in ("ean", "gtin", "barcode"):
                if key in value:
                    for candidate in values_from_any(value.get(key)):
                        add(candidate)

            marker = " ".join(str(value.get(key, "")) for key in ("id", "name", "label", "code")).lower()
            if any(token in marker for token in ("ean", "gtin", "barcode")):
                for key in ("value", "values", "displayValue", "displayValues"):
                    for candidate in values_from_any(value.get(key)):
                        add(candidate)

            if lower_parent in {"ean", "gtin", "barcode"}:
                for candidate in values_from_any(value):
                    add(candidate)

            external = value.get("external")
            if isinstance(external, dict):
                add(external.get("id"))

            for key, child in value.items():
                walk(child, str(key))
        elif isinstance(value, list):
            for child in value:
                walk(child, parent_key)
        elif parent_key.lower() in {"ean", "gtin", "barcode"}:
            add(value)

    walk(payload)
    return found


def offer_details(offer_id):
    return allegro_get(f"/sale/product-offers/{offer_id}")


def enrich_offer_with_warehouse(raw):
    offer = dict(raw)
    normalized = normalize_offer(offer)
    offer_id = normalized["id"]
    eans = extract_offer_eans(offer)
    if not eans and offer_id:
        try:
            details = offer_details(offer_id)
            eans = extract_offer_eans(details)
            offer.setdefault("details_ean_source", True)
        except ApiError:
            eans = []

    matched_ean = ""
    matched_record = None
    for ean in eans:
        matched_ean, matched_record = warehouse_record_by_ean(ean)
        if matched_record:
            break

    offer["ean"] = eans[0] if eans else ""
    offer["warehouse"] = None
    if matched_record:
        allegro_stock = as_int(normalized.get("stock"), 0)
        offer["warehouse"] = {
            "ean": matched_ean,
            "name": matched_record.get("name", ""),
            "quantity": as_int(matched_record.get("quantity"), 0),
            "free_stock": as_int(matched_record.get("quantity"), 0) - allegro_stock,
            "match": "ean",
        }
        warehouse = read_warehouse()
        record = warehouse["items"].get(matched_ean)
        if record is not None:
            record["allegro_offer_id"] = offer_id
            record["allegro_stock"] = allegro_stock
            record["updated_at"] = int(time.time())
            write_warehouse(warehouse)
    return offer


def enrich_offers_payload(payload):
    key = "offers" if isinstance(payload.get("offers"), list) else "items"
    if not isinstance(payload.get(key), list):
        return payload
    enriched = []
    for offer in payload.get(key, []):
        try:
            enriched.append(enrich_offer_with_warehouse(offer))
        except Exception:
            enriched.append(offer)
    payload[key] = enriched
    return payload


def order_money(value):
    if not isinstance(value, dict):
        return {"amount": 0.0, "currency": "PLN"}
    try:
        amount = float(value.get("amount") or 0)
    except (TypeError, ValueError):
        amount = 0.0
    return {"amount": round(amount, 2), "currency": value.get("currency") or "PLN"}


def offer_warehouse_context(offer_id):
    offer_id = str(offer_id or "").strip()
    if not offer_id:
        return {"ean": "", "warehouse": None}
    warehouse = read_warehouse()
    for ean, record in warehouse.get("items", {}).items():
        if str(record.get("allegro_offer_id", "")).strip() == offer_id:
            return {
                "ean": str(ean),
                "warehouse": {
                    "ean": str(ean),
                    "name": record.get("name", ""),
                    "quantity": as_int(record.get("quantity"), 0),
                    "match": "offer_id",
                },
            }

    eans = []
    try:
        eans = extract_offer_eans(offer_details(offer_id))
    except ApiError:
        eans = []
    for ean in eans:
        matched_ean, record = warehouse_record_by_ean(ean)
        if record:
            warehouse = read_warehouse()
            stored = warehouse["items"].get(matched_ean)
            if stored is not None:
                stored["allegro_offer_id"] = offer_id
                stored["updated_at"] = int(time.time())
                write_warehouse(warehouse)
            return {
                "ean": matched_ean,
                "warehouse": {
                    "ean": matched_ean,
                    "name": record.get("name", ""),
                    "quantity": as_int(record.get("quantity"), 0),
                    "match": "ean",
                },
            }
    return {"ean": eans[0] if eans else "", "warehouse": None}


def normalize_order_line_item(row):
    offer = row.get("offer") or {}
    offer_id = str(offer.get("id") or "").strip()
    context = offer_warehouse_context(offer_id)
    quantity = as_int(row.get("quantity"), 0)
    warehouse = context.get("warehouse")
    if warehouse:
        warehouse = dict(warehouse)
        warehouse["after_issue"] = as_int(warehouse.get("quantity"), 0) - quantity
    return {
        "id": str(row.get("id") or ""),
        "offer_id": offer_id,
        "name": offer.get("name") or row.get("name") or "",
        "quantity": quantity,
        "price": order_money(row.get("price")),
        "bought_at": row.get("boughtAt", ""),
        "ean": context.get("ean", ""),
        "warehouse": warehouse,
    }


def normalize_allegro_order(order):
    line_items = [normalize_order_line_item(row) for row in order.get("lineItems", [])]
    summary = order.get("summary") or {}
    payment = order.get("payment") or {}
    fulfillment = order.get("fulfillment") or {}
    delivery = order.get("delivery") or {}
    buyer = order.get("buyer") or {}
    return {
        "id": str(order.get("id") or ""),
        "status": order.get("status", ""),
        "fulfillment_status": fulfillment.get("status", ""),
        "updated_at": order.get("updatedAt", ""),
        "bought_at": max([item.get("bought_at", "") for item in line_items] or [""]),
        "buyer_login": buyer.get("login", ""),
        "payment_status": payment.get("type", "") or payment.get("status", ""),
        "total_to_pay": order_money(summary.get("totalToPay")),
        "delivery_method": (delivery.get("method") or {}).get("name", ""),
        "delivery_method_id": (delivery.get("method") or {}).get("id", ""),
        "items_count": sum(as_int(item.get("quantity"), 0) for item in line_items),
        "line_items": line_items,
    }


def fetch_allegro_orders(query):
    params = {
        "limit": query.get("limit", ["50"])[0],
        "offset": query.get("offset", ["0"])[0],
        "sort": query.get("sort", ["-lineItems.boughtAt"])[0],
    }
    status = query.get("status", [""])[0].strip()
    fulfillment_status = query.get("fulfillment.status", [""])[0].strip()
    if status:
        params["status"] = status
    if fulfillment_status:
        params["fulfillment.status"] = fulfillment_status
    payload = allegro_get("/order/checkout-forms", params)
    checkout_forms = payload.get("checkoutForms", [])
    return {
        "orders": [normalize_allegro_order(order) for order in checkout_forms],
        "count": payload.get("count"),
        "totalCount": payload.get("totalCount"),
    }


def fetch_delivery_services():
    payload = allegro_get("/shipment-management/delivery-services")
    services = []
    for service in payload.get("services", []):
        service_id = service.get("id") or {}
        additional_services = service.get("additionalServices") or []
        services.append({
            "delivery_method_id": service_id.get("deliveryMethodId", ""),
            "credentials_id": service_id.get("credentialsId"),
            "name": service.get("name", ""),
            "carrier_id": service.get("carrierId", ""),
            "owner": service.get("owner", ""),
            "package_types": service.get("packageTypes") or [],
            "additional_services": [
                {
                    "id": item.get("id"),
                    "name": item.get("name", ""),
                    "description": item.get("description", ""),
                }
                for item in additional_services
                if item.get("id")
            ],
        })
    return {"services": services, "count": len(services)}


def get_allegro_order(order_id):
    return allegro_get(f"/order/checkout-forms/{order_id}")


def public_shipping_settings():
    shipping = read_shipping()
    package = shipping.get("package", {})
    return {
        "sender": shipping.get("sender", {}),
        "service": {
            "delivery_method_id": str(shipping.get("service", {}).get("delivery_method_id", "") or ""),
            "credentials_id": str(shipping.get("service", {}).get("credentials_id", "") or ""),
            "carrier_mode": str(shipping.get("service", {}).get("carrier_mode", "AUTO") or "AUTO").upper(),
        },
        "package": {
            "type": package.get("type", "PACKAGE"),
            "length": as_int(package.get("length"), 20),
            "width": as_int(package.get("width"), 15),
            "height": as_int(package.get("height"), 10),
            "weight": float(package.get("weight", 1) or 1),
            "locker_size": str(package.get("locker_size", "B") or "B").upper(),
            "sending_at_point": bool(package.get("sending_at_point", True)),
            "page_size": package.get("page_size", "A6"),
        },
    }


def save_shipping_settings(payload):
    sender = payload.get("sender", {})
    package = payload.get("package", {})
    service = payload.get("service", {})
    if not isinstance(sender, dict) or not isinstance(package, dict) or not isinstance(service, dict):
        raise ApiError(400, {"message": "Niepoprawne ustawienia etykiet."})
    required = ["name", "street", "postalCode", "city", "countryCode", "email", "phone"]
    missing = [field for field in required if not str(sender.get(field, "")).strip()]
    if missing:
        raise ApiError(400, {"message": "Uzupełnij dane nadawcy: " + ", ".join(missing)})

    normalized = {
        "sender": {
            "name": str(sender.get("name", "")).strip(),
            "company": str(sender.get("company", "")).strip(),
            "street": str(sender.get("street", "")).strip(),
            "postalCode": str(sender.get("postalCode", "")).strip(),
            "city": str(sender.get("city", "")).strip(),
            "countryCode": str(sender.get("countryCode", "PL") or "PL").strip().upper(),
            "email": str(sender.get("email", "")).strip(),
            "phone": str(sender.get("phone", "")).strip(),
            "point": str(sender.get("point", "")).strip(),
        },
        "service": {
            "delivery_method_id": str(service.get("delivery_method_id", "") or "").strip(),
            "credentials_id": str(service.get("credentials_id", "") or "").strip(),
            "carrier_mode": str(service.get("carrier_mode", "AUTO") or "AUTO").strip().upper(),
        },
        "package": {
            "type": str(package.get("type", "PACKAGE") or "PACKAGE").strip().upper(),
            "length": max(1, as_int(package.get("length"), 20)),
            "width": max(1, as_int(package.get("width"), 15)),
            "height": max(1, as_int(package.get("height"), 10)),
            "weight": max(0.01, float(package.get("weight", 1) or 1)),
            "locker_size": str(package.get("locker_size", "B") or "B").strip().upper(),
            "sending_at_point": bool(package.get("sending_at_point", True)),
            "page_size": str(package.get("page_size", "A6") or "A6").strip().upper(),
        },
    }
    write_shipping(normalized)
    return public_shipping_settings()


def compact_address(payload, buyer=None):
    payload = payload or {}
    buyer = buyer or {}
    first = str(payload.get("firstName", "") or "").strip()
    last = str(payload.get("lastName", "") or "").strip()
    name = str(payload.get("name", "") or f"{first} {last}").strip() or str(buyer.get("login", "")).strip()
    receiver = {
        "name": name,
        "company": str(payload.get("companyName", "") or payload.get("company", "") or "").strip(),
        "street": str(payload.get("street", "") or "").strip(),
        "postalCode": str(payload.get("zipCode", "") or payload.get("postCode", "") or payload.get("postalCode", "") or "").strip(),
        "city": str(payload.get("city", "") or "").strip(),
        "countryCode": str(payload.get("countryCode", "PL") or "PL").strip(),
        "email": str(buyer.get("email", "") or payload.get("email", "") or "").strip(),
        "phone": str(payload.get("phoneNumber", "") or payload.get("phone", "") or buyer.get("phoneNumber", "") or "").strip(),
    }
    return {key: value for key, value in receiver.items() if value}


def receiver_from_order(order):
    delivery = order.get("delivery") or {}
    receiver = compact_address(delivery.get("address") or {}, order.get("buyer") or {})
    pickup = delivery.get("pickupPoint") or {}
    if pickup.get("id"):
        receiver["point"] = str(pickup.get("id"))
    required = ["name", "street", "postalCode", "city", "countryCode", "email", "phone"]
    missing = [field for field in required if not receiver.get(field)]
    if missing:
        raise ApiError(400, {"message": "Brakuje danych odbiorcy z zamówienia Allegro: " + ", ".join(missing)})
    return receiver


INPOST_LOCKER_DIMENSIONS = {
    "A": {"length": 64, "width": 38, "height": 8},
    "B": {"length": 64, "width": 38, "height": 19},
    "C": {"length": 64, "width": 38, "height": 41},
}


def service_matches(service, delivery_method_id, credentials_id=""):
    if str(service.get("delivery_method_id", "")) != str(delivery_method_id):
        return False
    expected_credentials = str(credentials_id or "")
    service_credentials = str(service.get("credentials_id") or "")
    return not expected_credentials or expected_credentials == service_credentials


def resolve_delivery_service(delivery_method_id, credentials_id=""):
    services = fetch_delivery_services().get("services", [])
    for service in services:
        if service_matches(service, delivery_method_id, credentials_id):
            return service
    return None


def is_inpost_service(service, delivery_method_id=""):
    haystack = " ".join([
        str((service or {}).get("carrier_id", "")),
        str((service or {}).get("name", "")),
        str(delivery_method_id),
    ]).upper()
    return "INPOST" in haystack


def package_dimensions(package, use_locker_size):
    if use_locker_size:
        size = str(package.get("locker_size", "B") or "B").upper()
        return INPOST_LOCKER_DIMENSIONS.get(size, INPOST_LOCKER_DIMENSIONS["B"])
    return {
        "length": max(1, as_int(package.get("length"), 20)),
        "width": max(1, as_int(package.get("width"), 15)),
        "height": max(1, as_int(package.get("height"), 10)),
    }


def shipment_package(order, settings, service=None, delivery_method_id=""):
    package = settings.get("package", {})
    service_package_types = (service or {}).get("package_types") or []
    package_type = package.get("type", "PACKAGE")
    if service_package_types and package_type not in service_package_types:
        package_type = service_package_types[0]
    carrier_mode = (settings.get("service", {}) or {}).get("carrier_mode", "AUTO")
    use_locker_size = carrier_mode == "INPOST_LOCKER" or (carrier_mode == "AUTO" and is_inpost_service(service, delivery_method_id))
    dimensions = package_dimensions(package, use_locker_size)
    text = ", ".join((item.get("offer") or {}).get("name", "")[:40] for item in order.get("lineItems", [])[:3])
    return {
        "type": package_type,
        "length": {"value": dimensions["length"], "unit": "CENTIMETER"},
        "width": {"value": dimensions["width"], "unit": "CENTIMETER"},
        "height": {"value": dimensions["height"], "unit": "CENTIMETER"},
        "weight": {"value": float(package.get("weight", 1) or 1), "unit": "KILOGRAMS"},
        "textOnLabel": text or "zamowienie",
    }


def label_settings_for_payload(base_settings, payload):
    settings = {
        "sender": dict(base_settings.get("sender", {})),
        "service": dict(base_settings.get("service", {})),
        "package": dict(base_settings.get("package", {})),
    }
    payload_service = payload.get("service") if isinstance(payload.get("service"), dict) else {}
    payload_package = payload.get("package") if isinstance(payload.get("package"), dict) else {}
    if payload_service.get("carrier_mode"):
        settings["service"]["carrier_mode"] = str(payload_service.get("carrier_mode")).strip().upper()
    if "length" in payload_package:
        settings["package"]["length"] = max(1, as_int(payload_package.get("length"), settings["package"].get("length", 20)))
    if "width" in payload_package:
        settings["package"]["width"] = max(1, as_int(payload_package.get("width"), settings["package"].get("width", 15)))
    if "height" in payload_package:
        settings["package"]["height"] = max(1, as_int(payload_package.get("height"), settings["package"].get("height", 10)))
    if "weight" in payload_package:
        settings["package"]["weight"] = max(0.01, float(payload_package.get("weight") or settings["package"].get("weight", 1)))
    if payload_package.get("locker_size"):
        settings["package"]["locker_size"] = str(payload_package.get("locker_size")).strip().upper()
    if "sending_at_point" in payload_package:
        settings["package"]["sending_at_point"] = bool(payload_package.get("sending_at_point"))
    return settings


def allegro_error_summary(payload):
    errors = payload.get("errors") if isinstance(payload, dict) else None
    if not errors:
        return None
    parts = []
    for item in errors[:3]:
        message = item.get("userMessage") or item.get("message") or item.get("code")
        path = item.get("path")
        if path:
            parts.append(f"{path}: {message}")
        elif message:
            parts.append(message)
    return "; ".join(parts) if parts else None


def create_label_for_order(order_id, payload=None):
    payload = payload or {}
    settings = label_settings_for_payload(public_shipping_settings(), payload)
    sender = {key: value for key, value in settings.get("sender", {}).items() if value}
    if not sender:
        raise ApiError(400, {"message": "Najpierw zapisz dane nadawcy do etykiet."})

    try:
        order = get_allegro_order(order_id)
    except ApiError as error:
        raise ApiError(error.status, {"step": "order_details", "message": "Allegro odmówiło pobrania szczegółów zamówienia.", "allegro": error.payload})
    delivery = order.get("delivery") or {}
    method = delivery.get("method") or {}
    service_settings = settings.get("service", {}) or {}
    delivery_method_id = str(payload.get("deliveryMethodId") or service_settings.get("delivery_method_id") or method.get("id") or "").strip()
    credentials_id = str(payload.get("credentialsId") or service_settings.get("credentials_id") or "").strip()
    if not delivery_method_id:
        raise ApiError(400, {"message": "Nie udało się ustalić metody dostawy dla zamówienia."})
    try:
        service = resolve_delivery_service(delivery_method_id, credentials_id)
    except ApiError as error:
        raise ApiError(error.status, {
            "step": "delivery_services",
            "message": "Allegro odmówiło pobrania usług Wysyłam z Allegro. To zwykle oznacza brak dostępu konta do WzA albo token bez aktualnego uprawnienia shipments.",
            "allegro": error.payload,
        })
    if not service:
        raise ApiError(400, {
            "step": "delivery_services",
            "message": "Ta metoda dostawy z zamówienia nie jest dostępna w usługach Wysyłam z Allegro dla tego konta. Kliknij „Sprawdź usługi dostawy” i wybierz dostępną usługę albo sprawdź ustawienia WzA w Allegro.",
            "deliveryMethodId": delivery_method_id,
            "credentialsId": credentials_id or None,
            "orderDeliveryMethod": method,
        })
    if not credentials_id and str(service.get("owner", "")).upper() == "CLIENT" and service.get("credentials_id"):
        credentials_id = str(service.get("credentials_id")).strip()

    command_id = str(uuid.uuid4())
    command_input = {
        "deliveryMethodId": delivery_method_id,
        "sender": sender,
        "receiver": receiver_from_order(order),
        "referenceNumber": str(order_id)[:35],
        "packages": [shipment_package(order, settings, service, delivery_method_id)],
        "labelFormat": "PDF",
    }
    if credentials_id:
        command_input["credentialsId"] = credentials_id
    if is_inpost_service(service, delivery_method_id) and settings.get("package", {}).get("sending_at_point", True):
        available = {item.get("id") for item in (service or {}).get("additional_services", [])}
        if not available or "sendingAtPoint" in available:
            command_input["additionalServices"] = ["sendingAtPoint"]
    command = {
        "commandId": command_id,
        "input": command_input,
    }

    try:
        allegro_post("/shipment-management/shipments/create-commands", command)
    except ApiError as error:
        message = "Allegro odmówiło utworzenia przesyłki."
        summary = allegro_error_summary(error.payload)
        if summary:
            message += " " + summary
        if isinstance(error.payload, dict) and any(item.get("code") == "AccessDenied" for item in error.payload.get("errors", [])):
            message += " Sprawdź, czy konto ma aktywne Wysyłam z Allegro dla tej metody dostawy oraz czy token był odświeżony po dodaniu uprawnień shipments."
        raise ApiError(error.status, {"step": "shipment_create", "message": message, "deliveryMethodId": delivery_method_id, "credentialsId": credentials_id or None, "service": service, "request": command, "allegro": error.payload})
    status_payload = None
    for _ in range(8):
        time.sleep(1)
        try:
            status_payload = allegro_get(f"/shipment-management/shipments/create-commands/{command_id}")
        except ApiError as error:
            raise ApiError(error.status, {"step": "shipment_status", "message": "Allegro odmówiło sprawdzenia statusu przesyłki.", "commandId": command_id, "allegro": error.payload})
        if status_payload.get("status") == "SUCCESS":
            break
        if status_payload.get("status") == "ERROR":
            message = "Allegro nie utworzyło przesyłki."
            summary = allegro_error_summary(status_payload)
            if summary:
                message += " " + summary
            status_payload["message"] = message
            status_payload["step"] = "shipment_status"
            status_payload["request"] = command
            raise ApiError(400, status_payload)
    if not status_payload or status_payload.get("status") != "SUCCESS":
        return {"status": "IN_PROGRESS", "commandId": command_id, "message": "Etykieta jeszcze się tworzy. Spróbuj ponownie za chwilę."}

    shipment_id = status_payload.get("shipmentId")
    if not shipment_id:
        raise ApiError(400, {"message": "Allegro nie zwróciło ID przesyłki.", "details": status_payload})

    label_payload = {
        "shipmentIds": [shipment_id],
        "pageSize": settings.get("package", {}).get("page_size", "A6"),
        "cutLine": True,
        "summaryReport": {"placement": "LAST", "fields": ["ORDER_ID", "ITEMS", "WAYBILL"]},
    }
    headers = allegro_headers(True)
    headers["Accept"] = "application/octet-stream"
    try:
        _, label_bytes, _ = http_binary("POST", env_urls()["api"] + "/shipment-management/label", label_payload, headers)
    except ApiError as error:
        raise ApiError(error.status, {"step": "label_download", "message": "Allegro odmówiło pobrania etykiety.", "shipmentId": shipment_id, "allegro": error.payload})
    LABELS_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"allegro-{order_id}-{shipment_id}.pdf".replace("/", "-")
    target = LABELS_DIR / filename
    target.write_bytes(label_bytes)
    return {
        "status": "READY",
        "order_id": str(order_id),
        "shipment_id": shipment_id,
        "command_id": command_id,
        "label_url": f"/api/allegro/labels/{filename}",
        "filename": filename,
    }


def record_to_inventory_item(item_id, record):
    allegro_stock = as_int(record.get("allegro_stock", record.get("last_allegro_stock")), 0)
    total_stock = as_int(record.get("total_stock"), allegro_stock)
    return {
        "id": str(item_id),
        "name": record.get("name", ""),
        "status": record.get("status", "LOCAL"),
        "stock": allegro_stock,
        "allegro_stock": allegro_stock,
        "total_stock": total_stock,
        "reserved_stock": total_stock - allegro_stock,
        "sku": record.get("sku", ""),
        "local_only": bool(record.get("local_only", str(item_id).startswith("local:"))),
    }


def add_inventory_product(payload):
    name = str(payload.get("name", "")).strip()
    sku = str(payload.get("sku", "")).strip()
    offer_id = str(payload.get("offer_id", "")).strip()
    total_stock = payload.get("total_stock")
    allegro_stock = payload.get("allegro_stock", 0)

    if not name:
        raise ApiError(400, {"message": "Podaj nazwę produktu."})
    if not isinstance(total_stock, int) or total_stock < 0:
        raise ApiError(400, {"message": "Magazyn ogólny musi być liczbą całkowitą od 0 w górę."})
    if not isinstance(allegro_stock, int) or allegro_stock < 0:
        raise ApiError(400, {"message": "Stan Allegro musi być liczbą całkowitą od 0 w górę."})
    if allegro_stock > total_stock:
        raise ApiError(400, {"message": "Na Allegro nie może być więcej sztuk niż w magazynie ogólnym."})

    item_id = offer_id or f"local:{sku or uuid.uuid4()}"
    inventory, record = inventory_record(item_id)
    record.update({
        "sku": sku,
        "name": name,
        "status": "LOCAL" if not offer_id else record.get("status", "MANUAL"),
        "total_stock": total_stock,
        "allegro_stock": allegro_stock,
        "last_allegro_stock": allegro_stock,
        "local_only": not bool(offer_id),
        "updated_at": int(time.time()),
    })
    write_inventory(inventory)
    return record_to_inventory_item(item_id, record)


def get_config():
    config = read_json(CONFIG_FILE, {})
    env = config.get("environment") or "production"
    if env not in ENVIRONMENTS:
        env = "production"
    return {
        "client_id": config.get("client_id", ""),
        "client_secret": config.get("client_secret", ""),
        "environment": env,
    }


def public_config():
    tokens = read_json(TOKEN_FILE, {}) if TOKEN_FILE.exists() else {}
    token_scopes = set(str(tokens.get("scope", "") or "").split())
    required_scopes = set(SCOPES.split())
    missing_scopes = sorted(required_scopes - token_scopes) if tokens else []
    config = get_config()
    return {
        "client_id": config["client_id"],
        "client_secret_set": bool(config["client_secret"]),
        "environment": config["environment"],
        "has_tokens": TOKEN_FILE.exists(),
        "requested_scopes": sorted(required_scopes),
        "token_scopes": sorted(token_scopes),
        "missing_scopes": missing_scopes,
    }


def env_urls():
    return ENVIRONMENTS[get_config()["environment"]]


def basic_auth(config):
    raw = f"{config['client_id']}:{config['client_secret']}".encode("utf-8")
    return "Basic " + base64.b64encode(raw).decode("ascii")


def http_json(method, url, body=None, headers=None, timeout=30):
    headers = headers or {}
    data = None
    if body is not None:
        if isinstance(body, dict):
            data = json.dumps(body).encode("utf-8")
            headers.setdefault("Content-Type", JSON_MEDIA)
        else:
            data = body

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            text = response.read().decode("utf-8")
            return response.status, json.loads(text) if text else {}
    except urllib.error.HTTPError as error:
        text = error.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            payload = {"message": text}
        raise ApiError(error.code, payload)
    except urllib.error.URLError as error:
        raise ApiError(0, {"message": str(error.reason)})


def http_json_with_headers(method, url, body=None, headers=None, timeout=30):
    headers = headers or {}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers.setdefault("Content-Type", JSON_MEDIA)

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            text = response.read().decode("utf-8")
            payload = json.loads(text) if text else {}
            return response.status, payload, dict(response.headers.items())
    except urllib.error.HTTPError as error:
        text = error.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            payload = {"message": text}
        raise ApiError(error.code, payload)
    except urllib.error.URLError as error:
        raise ApiError(0, {"message": str(error.reason)})


def http_form(method, url, form, headers=None):
    headers = headers or {}
    headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
    body = urlencode(form).encode("utf-8")
    return http_json(method, url, body=body, headers=headers)


def http_binary(method, url, body=None, headers=None, timeout=60):
    headers = headers or {}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers.setdefault("Content-Type", JSON_MEDIA)
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return response.status, response.read(), dict(response.headers.items())
    except urllib.error.HTTPError as error:
        text = error.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            payload = {"message": text}
        raise ApiError(error.code, payload)
    except urllib.error.URLError as error:
        raise ApiError(0, {"message": str(error.reason)})


class ApiError(Exception):
    def __init__(self, status, payload):
        super().__init__(str(payload))
        self.status = status
        self.payload = payload


class ApiResponse:
    def __init__(self, payload, status=200, headers=None):
        self.payload = payload
        self.status = status
        self.headers = headers or {}


def read_auth():
    payload = read_json(AUTH_FILE, {"users": {}})
    if not isinstance(payload, dict):
        return {"users": {}}
    payload.setdefault("users", {})
    return payload


def write_auth(payload):
    write_json(AUTH_FILE, payload)


def read_sessions():
    payload = read_json(SESSIONS_FILE, {"sessions": {}})
    if not isinstance(payload, dict):
        return {"sessions": {}}
    payload.setdefault("sessions", {})
    return payload


def write_sessions(payload):
    write_json(SESSIONS_FILE, payload)


def app_auth_setup_required():
    return not bool(read_auth().get("users"))


def normalize_username(value):
    username = str(value or "admin").strip()
    if not username:
        username = "admin"
    if len(username) > 40 or any(ch in username for ch in "\r\n\t"):
        raise ApiError(400, {"message": "Login ma niepoprawny format."})
    return username


def validate_password(password):
    if not isinstance(password, str):
        raise ApiError(400, {"message": "Podaj hasło."})
    if len(password) < 10:
        raise ApiError(400, {"message": "Hasło musi mieć minimum 10 znaków."})
    if len(password) > 256:
        raise ApiError(400, {"message": "Hasło jest zbyt długie."})


def hash_password(password):
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        PASSWORD_ITERATIONS,
    )
    return {
        "algorithm": "pbkdf2_sha256",
        "iterations": PASSWORD_ITERATIONS,
        "salt": base64.b64encode(salt).decode("ascii"),
        "password_hash": base64.b64encode(digest).decode("ascii"),
    }


def verify_password(password, record):
    try:
        iterations = int(record.get("iterations") or PASSWORD_ITERATIONS)
        salt = base64.b64decode(record.get("salt", ""))
        expected = base64.b64decode(record.get("password_hash", ""))
    except (ValueError, TypeError):
        return False
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        iterations,
    )
    return hmac.compare_digest(digest, expected)


def parse_cookies(headers):
    raw = headers.get("Cookie", "") if headers else ""
    cookies = {}
    for part in raw.split(";"):
        if "=" not in part:
            continue
        name, value = part.split("=", 1)
        cookies[name.strip()] = value.strip()
    return cookies


def session_hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def session_cookie(token):
    return (
        f"{SESSION_COOKIE}={token}; Path=/; HttpOnly; "
        f"SameSite=Strict; Max-Age={SESSION_TTL_SECONDS}"
    )


def clear_session_cookie():
    return f"{SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"


def cleanup_sessions(sessions):
    now = int(time.time())
    active = {
        token: session
        for token, session in sessions.get("sessions", {}).items()
        if as_int(session.get("expires_at"), 0) > now
    }
    changed = len(active) != len(sessions.get("sessions", {}))
    sessions["sessions"] = active
    return changed


def create_session(username):
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    sessions = read_sessions()
    cleanup_sessions(sessions)
    sessions["sessions"][session_hash(token)] = {
        "username": username,
        "created_at": now,
        "expires_at": now + SESSION_TTL_SECONDS,
    }
    write_sessions(sessions)
    return token


def current_app_session(headers):
    token = parse_cookies(headers).get(SESSION_COOKIE)
    if not token:
        return None
    sessions = read_sessions()
    changed = cleanup_sessions(sessions)
    session = sessions.get("sessions", {}).get(session_hash(token))
    if changed:
        write_sessions(sessions)
    return session


def require_app_auth(headers):
    if app_auth_setup_required():
        raise ApiError(401, {"code": "APP_AUTH_REQUIRED", "message": "Najpierw utwórz konto administratora programu."})
    session = current_app_session(headers)
    if not session:
        raise ApiError(401, {"code": "APP_AUTH_REQUIRED", "message": "Zaloguj się do programu."})
    return session


def public_app_session(headers):
    session = current_app_session(headers)
    return {
        "setup_required": app_auth_setup_required(),
        "authenticated": bool(session),
        "username": session.get("username", "") if session else "",
    }


def login_failures_for(client_ip):
    now = int(time.time())
    failures = [
        stamp for stamp in LOGIN_ATTEMPTS.get(client_ip, [])
        if now - stamp < LOGIN_WINDOW_SECONDS
    ]
    LOGIN_ATTEMPTS[client_ip] = failures
    return failures


def assert_login_allowed(client_ip):
    if len(login_failures_for(client_ip)) >= LOGIN_MAX_FAILURES:
        raise ApiError(429, {"message": "Za dużo błędnych prób. Spróbuj ponownie za kilka minut."})


def record_login_failure(client_ip):
    failures = login_failures_for(client_ip)
    failures.append(int(time.time()))
    LOGIN_ATTEMPTS[client_ip] = failures


def clear_login_failures(client_ip):
    LOGIN_ATTEMPTS.pop(client_ip, None)


def setup_app_auth(payload):
    if not app_auth_setup_required():
        raise ApiError(409, {"message": "Konto administratora już istnieje."})
    username = normalize_username(payload.get("username"))
    password = payload.get("password", "")
    password_confirm = payload.get("password_confirm")
    if password_confirm is not None and password != password_confirm:
        raise ApiError(400, {"message": "Hasła nie są takie same."})
    validate_password(password)

    auth = {"users": {}}
    auth["users"][username] = {
        **hash_password(password),
        "role": "admin",
        "created_at": int(time.time()),
    }
    write_auth(auth)
    token = create_session(username)
    return ApiResponse(
        {"ok": True, "username": username, "setup_required": False, "authenticated": True},
        headers={"Set-Cookie": session_cookie(token)},
    )


def login_app_user(payload, client_ip):
    if app_auth_setup_required():
        raise ApiError(409, {"message": "Najpierw utwórz konto administratora."})
    assert_login_allowed(client_ip)
    username = normalize_username(payload.get("username"))
    password = payload.get("password", "")
    user = read_auth().get("users", {}).get(username)
    if not user or not isinstance(password, str) or not verify_password(password, user):
        record_login_failure(client_ip)
        raise ApiError(401, {"message": "Niepoprawny login lub hasło."})

    clear_login_failures(client_ip)
    token = create_session(username)
    return ApiResponse(
        {"ok": True, "username": username, "setup_required": False, "authenticated": True},
        headers={"Set-Cookie": session_cookie(token)},
    )


def logout_app_user(headers):
    token = parse_cookies(headers).get(SESSION_COOKIE)
    if token:
        sessions = read_sessions()
        sessions.get("sessions", {}).pop(session_hash(token), None)
        write_sessions(sessions)
    return ApiResponse({"ok": True}, headers={"Set-Cookie": clear_session_cookie()})


def require_config():
    config = get_config()
    if not config["client_id"] or not config["client_secret"]:
        raise ApiError(400, {"message": "Najpierw wpisz Client ID i Client Secret aplikacji Allegro."})
    return config


def save_tokens(tokens):
    tokens = dict(tokens)
    tokens["saved_at"] = int(time.time())
    tokens["expires_at"] = int(time.time()) + int(tokens.get("expires_in", 0)) - 60
    write_json(TOKEN_FILE, tokens)


def get_access_token():
    tokens = read_json(TOKEN_FILE, {})
    if not tokens.get("access_token"):
        raise ApiError(401, {"message": "Brak autoryzacji. Uruchom logowanie Allegro."})

    if tokens.get("expires_at", 0) > int(time.time()):
        return tokens["access_token"]

    refresh = tokens.get("refresh_token")
    if not refresh:
        raise ApiError(401, {"message": "Token wygasł i nie ma refresh tokena. Zaloguj się ponownie."})

    config = require_config()
    status, fresh = http_form(
        "POST",
        env_urls()["auth"] + "/auth/oauth/token",
        {"grant_type": "refresh_token", "refresh_token": refresh},
        {"Authorization": basic_auth(config)},
    )
    if status != 200:
        raise ApiError(status, fresh)
    save_tokens(fresh)
    return fresh["access_token"]


def allegro_headers(include_content=False):
    headers = {
        "Authorization": "Bearer " + get_access_token(),
        "Accept": JSON_MEDIA,
        "Accept-Language": "pl-PL",
    }
    if include_content:
        headers["Content-Type"] = JSON_MEDIA
    return headers


def allegro_get(path, query=None):
    query = query or {}
    url = env_urls()["api"] + path
    if query:
        url += "?" + urlencode(query, doseq=True)
    return http_json("GET", url, headers=allegro_headers())[1]


def allegro_put(path, payload):
    return http_json("PUT", env_urls()["api"] + path, payload, allegro_headers(True))[1]


def allegro_post(path, payload):
    return http_json("POST", env_urls()["api"] + path, payload, allegro_headers(True))[1]


def allegro_post_with_headers(path, payload):
    return http_json_with_headers("POST", env_urls()["api"] + path, payload, allegro_headers(True))


def fetch_offer_stock(offer_id):
    payload = allegro_get(f"/sale/product-offers/{offer_id}/parts", {"include": "stock"})
    stock = payload.get("stock") or {}
    current = {
        "id": offer_id,
        "stock": stock.get("available"),
        "unit": stock.get("unit"),
    }
    apply_allegro_stock_change(offer_id, current["stock"])
    inventory = read_inventory()
    record = inventory["items"].get(str(offer_id), {})
    total_stock = as_int(record.get("total_stock"), as_int(current["stock"], 0))
    current["total_stock"] = total_stock
    current["allegro_stock"] = as_int(current["stock"], 0)
    current["reserved_stock"] = total_stock - current["allegro_stock"]
    apply_linked_warehouse_stock(offer_id, current["allegro_stock"])
    return current


def apply_linked_warehouse_stock(offer_id, stock):
    warehouse = read_warehouse()
    changed = False
    for record in warehouse.get("items", {}).values():
        if str(record.get("allegro_offer_id", "")).strip() == str(offer_id):
            record["allegro_stock"] = as_int(stock, 0)
            record["updated_at"] = int(time.time())
            changed = True
    if changed:
        write_warehouse(warehouse)


def apply_allegro_stock_change(offer_id, new_stock):
    inventory, record = inventory_record(offer_id)
    new_stock = as_int(new_stock, 0)
    old_stock = record.get("last_allegro_stock")

    if old_stock is None:
        record["last_allegro_stock"] = new_stock
        record["allegro_stock"] = new_stock
        if "total_stock" not in record:
            record["total_stock"] = new_stock
        write_inventory(inventory)
        return

    old_stock = as_int(old_stock, new_stock)
    total_stock = as_int(record.get("total_stock"), old_stock)
    if new_stock < old_stock:
        total_stock = max(0, total_stock - (old_stock - new_stock))

    record["total_stock"] = total_stock
    record["allegro_stock"] = new_stock
    record["last_allegro_stock"] = new_stock
    record["updated_at"] = int(time.time())
    write_inventory(inventory)


def set_total_stock(offer_id, total_stock):
    inventory, record = inventory_record(offer_id)
    total_stock = as_int(total_stock, 0)
    allegro_stock = as_int(record.get("allegro_stock", record.get("last_allegro_stock")), 0)
    if total_stock < allegro_stock:
        raise ApiError(400, {"message": "Magazyn ogólny nie może być mniejszy niż liczba sztuk wystawiona na Allegro."})
    record["total_stock"] = total_stock
    record["updated_at"] = int(time.time())
    write_inventory(inventory)
    return {
        "id": str(offer_id),
        "total_stock": total_stock,
        "allegro_stock": allegro_stock,
        "reserved_stock": total_stock - allegro_stock,
    }


def sync_stock_events_once():
    sync = read_json(SYNC_FILE, {})
    params = {"limit": 100, "type": "OFFER_STOCK_CHANGED"}
    if sync.get("last_offer_event_id"):
        params["from"] = sync["last_offer_event_id"]

    payload = allegro_get("/sale/offer-events", params)
    events = payload.get("offerEvents", [])
    if events:
        sync["last_offer_event_id"] = events[-1].get("id")
        write_json(SYNC_FILE, sync)

    changed_ids = []
    for event in events:
        offer_id = (event.get("offer") or {}).get("id")
        if offer_id and offer_id not in changed_ids:
            changed_ids.append(offer_id)

    changed = []
    for offer_id in changed_ids:
        try:
            changed.append(fetch_offer_stock(offer_id))
        except ApiError as error:
            changed.append({"id": offer_id, "error": error.payload})
    return {"events": events, "changed": changed}


def stock_monitor_loop():
    while not STOCK_MONITOR_STOP.is_set():
        if not TOKEN_FILE.exists():
            STOCK_MONITOR_STOP.wait(STOCK_MONITOR_INTERVAL_SECONDS)
            continue
        try:
            sync_stock_events_once()
        except ApiError:
            pass
        except Exception:
            pass
        STOCK_MONITOR_STOP.wait(STOCK_MONITOR_INTERVAL_SECONDS)


def clear_test_data(payload):
    confirmation = str(payload.get("confirmation", "")).strip()
    targets = payload.get("targets", [])
    if confirmation != "WYCZYSC":
        raise ApiError(400, {"message": "Wpisz WYCZYSC, żeby potwierdzić czyszczenie danych."})
    if not isinstance(targets, list) or not targets:
        raise ApiError(400, {"message": "Wybierz przynajmniej jeden zakres danych do wyczyszczenia."})

    files = []
    for target in targets:
        key = str(target)
        if key not in CLEARABLE_DATA:
            raise ApiError(400, {"message": f"Nieznany zakres czyszczenia: {key}."})
        files.extend(CLEARABLE_DATA[key])

    cleared = []
    for path in sorted(set(files), key=lambda item: str(item)):
        resolved = path.resolve()
        if not str(resolved).startswith(str(DATA.resolve())):
            raise ApiError(400, {"message": "Niepoprawna ścieżka danych."})
        if resolved.exists():
            resolved.unlink()
            cleared.append(resolved.name)

    return {"ok": True, "cleared": cleared}


def route_api(method, path, query, body, headers=None, client_ip="local"):
    if method == "GET" and path == "/api/app-auth/session":
        return public_app_session(headers)

    if method == "POST" and path == "/api/app-auth/setup":
        return setup_app_auth(body or {})

    if method == "POST" and path == "/api/app-auth/login":
        return login_app_user(body or {}, client_ip or "local")

    if method == "POST" and path == "/api/app-auth/logout":
        return logout_app_user(headers)

    require_app_auth(headers)

    if method == "GET" and path == "/api/config":
        return public_config()

    if method == "POST" and path == "/api/config":
        payload = body or {}
        if payload.get("environment") not in ENVIRONMENTS:
            raise ApiError(400, {"message": "Niepoprawne środowisko API."})
        current = get_config()
        config = {
            "client_id": (payload.get("client_id") or "").strip(),
            "client_secret": payload.get("client_secret") or current["client_secret"],
            "environment": payload["environment"],
        }
        write_json(CONFIG_FILE, config)
        return public_config()

    if method == "POST" and path == "/api/auth/device/start":
        config = require_config()
        _, payload = http_form(
            "POST",
            env_urls()["auth"] + "/auth/oauth/device",
            {"client_id": config["client_id"], "scope": SCOPES},
            {"Authorization": basic_auth(config)},
        )
        return payload

    if method == "POST" and path == "/api/auth/device/poll":
        config = require_config()
        device_code = (body or {}).get("device_code", "")
        if not device_code:
            raise ApiError(400, {"message": "Brak device_code."})
        try:
            _, tokens = http_form(
                "POST",
                env_urls()["auth"] + "/auth/oauth/token",
                {
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                    "device_code": device_code,
                },
                {"Authorization": basic_auth(config)},
            )
        except ApiError as error:
            if error.status == 400 and error.payload.get("error") in {"authorization_pending", "slow_down"}:
                return {"pending": True, "error": error.payload.get("error")}
            raise
        save_tokens(tokens)
        return {"authorized": True}

    if method == "POST" and path == "/api/auth/logout":
        if TOKEN_FILE.exists():
            TOKEN_FILE.unlink()
        if SYNC_FILE.exists():
            SYNC_FILE.unlink()
        return {"ok": True}

    if method == "POST" and path == "/api/test-data/clear":
        return clear_test_data(body or {})

    if method == "GET" and path == "/api/shipping/settings":
        return public_shipping_settings()

    if method == "POST" and path == "/api/shipping/settings":
        return save_shipping_settings(body or {})

    if method == "GET" and path == "/api/warehouse":
        phrase = query.get("phrase", [""])[0]
        return {"items": list_warehouse(phrase)}

    if method == "GET" and path == "/api/warehouse/movements":
        limit = as_int(query.get("limit", ["200"])[0], 200)
        return {"movements": list_movements(limit)}

    if method == "GET" and path.startswith("/api/warehouse/products/"):
        ean = unquote(path.rsplit("/", 1)[-1])
        return product_card(ean)

    if method == "POST" and path == "/api/warehouse/products":
        return upsert_warehouse_product(body or {})

    if method == "POST" and path == "/api/warehouse/link-allegro":
        return link_allegro_offer(body or {})

    if method == "POST" and path == "/api/warehouse/quantity":
        payload = body or {}
        ean = str(payload.get("ean", "")).strip()
        quantity = payload.get("quantity")
        return update_warehouse_quantity(ean, quantity)

    if method == "POST" and path == "/api/warehouse/receipts":
        return receive_warehouse_items(body or {})

    if method == "POST" and path == "/api/warehouse/issues":
        return issue_warehouse_item(body or {})

    if method == "GET" and path == "/api/purchase-orders":
        phrase = query.get("phrase", [""])[0]
        status = query.get("status", [""])[0]
        return {"orders": list_purchase_orders(phrase, status)}

    if method == "POST" and path == "/api/purchase-orders":
        return create_purchase_order(body or {})

    if method == "GET" and path.startswith("/api/purchase-orders/"):
        order_id = path.rsplit("/", 1)[-1]
        return get_purchase_order(order_id)

    if method == "POST" and path.startswith("/api/purchase-orders/") and path.endswith("/receive"):
        order_id = path.split("/")[-2]
        return receive_purchase_order(order_id, body or {})

    if method == "GET" and path == "/api/offers":
        params = {
            "limit": query.get("limit", ["50"])[0],
            "offset": query.get("offset", ["0"])[0],
        }
        phrase = query.get("phrase", [""])[0].strip()
        status = query.get("status", ["ACTIVE"])[0].strip()
        if phrase:
            params["phrase"] = phrase
        if status:
            params["publication.status"] = status
        return enrich_offers_payload(allegro_get("/sale/offers", params))

    if method == "GET" and path == "/api/allegro/orders":
        return fetch_allegro_orders(query)

    if method == "GET" and path == "/api/allegro/delivery-services":
        return fetch_delivery_services()

    if method == "POST" and path.startswith("/api/allegro/orders/") and path.endswith("/label"):
        order_id = path.split("/")[-2]
        return create_label_for_order(order_id, body or {})

    if method == "GET" and path == "/api/inventory":
        params = {
            "limit": query.get("limit", ["100"])[0],
            "offset": query.get("offset", ["0"])[0],
        }
        phrase = query.get("phrase", [""])[0].strip()
        status = query.get("status", ["ACTIVE"])[0].strip()
        if phrase:
            params["phrase"] = phrase
        if status:
            params["publication.status"] = status
        payload = allegro_get("/sale/offers", params)
        items = [merge_inventory_offer(item) for item in payload.get("offers", [])]
        seen = {item["id"] for item in items}
        phrase_lower = phrase.lower()
        for item_id, record in read_inventory().get("items", {}).items():
            if item_id in seen:
                continue
            item = record_to_inventory_item(item_id, record)
            if phrase_lower and phrase_lower not in item.get("name", "").lower() and phrase_lower not in item.get("sku", "").lower():
                continue
            items.append(item)
        return {
            "items": items,
            "count": payload.get("count"),
            "totalCount": payload.get("totalCount"),
        }

    if method == "POST" and path == "/api/inventory/products":
        return add_inventory_product(body or {})

    if method == "POST" and path == "/api/inventory/local-stock":
        payload = body or {}
        offer_id = str(payload.get("offer_id", "")).strip()
        total_stock = payload.get("total_stock")
        if not offer_id:
            raise ApiError(400, {"message": "Brak ID oferty."})
        if not isinstance(total_stock, int) or total_stock < 0:
            raise ApiError(400, {"message": "Magazyn ogólny musi być liczbą całkowitą od 0 w górę."})
        return set_total_stock(offer_id, total_stock)

    if method == "GET" and path == "/api/stock/events":
        if not query.get("apply", ["1"])[0] == "1":
            result = sync_stock_events_once()
            return {"events": result["events"], "changed": []}
        return sync_stock_events_once()

    if method == "GET" and path == "/api/inventory/events":
        return route_api("GET", "/api/stock/events", query, body, headers, client_ip)

    if method == "GET" and path.startswith("/api/stock/current/"):
        offer_id = path.rsplit("/", 1)[-1]
        return fetch_offer_stock(offer_id)

    if method == "POST" and path == "/api/stock":
        payload = body or {}
        offer_id = str(payload.get("offer_id", "")).strip()
        quantity = payload.get("quantity")
        if not offer_id:
            raise ApiError(400, {"message": "Brak ID oferty."})
        if not isinstance(quantity, int) or quantity < 0:
            raise ApiError(400, {"message": "Stan musi być liczbą całkowitą od 0 w górę."})
        command_id = str(uuid.uuid4())
        command = {
            "modification": {"changeType": "FIXED", "value": quantity},
            "offerCriteria": [
                {"type": "CONTAINS_OFFERS", "offers": [{"id": offer_id}]}
            ],
        }
        result = allegro_put(f"/sale/offer-quantity-change-commands/{command_id}", command)
        inventory, record = inventory_record(offer_id)
        record["allegro_stock"] = quantity
        record["last_allegro_stock"] = quantity
        record["updated_at"] = int(time.time())
        write_inventory(inventory)
        return {"commandId": command_id, "result": result}

    if method == "POST" and path == "/api/inventory/stock":
        return route_api("POST", "/api/stock", query, body, headers, client_ip)

    if method == "POST" and path == "/api/stock/bulk":
        rows = (body or {}).get("rows", [])
        if not isinstance(rows, list) or not rows:
            raise ApiError(400, {"message": "Brak pozycji do aktualizacji."})
        normalized = []
        for row in rows[:1000]:
            offer_id = str(row.get("offer_id", "")).strip()
            quantity = row.get("quantity")
            if offer_id and isinstance(quantity, int) and quantity >= 0:
                normalized.append({"offer_id": offer_id, "quantity": quantity})
        if not normalized:
            raise ApiError(400, {"message": "Nie znaleziono poprawnych pozycji."})

        commands = []
        for row in normalized:
            command_id = str(uuid.uuid4())
            command = {
                "modification": {"changeType": "FIXED", "value": row["quantity"]},
                "offerCriteria": [
                    {"type": "CONTAINS_OFFERS", "offers": [{"id": row["offer_id"]}]}
                ],
            }
            result = allegro_put(f"/sale/offer-quantity-change-commands/{command_id}", command)
            inventory, record = inventory_record(row["offer_id"])
            record["allegro_stock"] = row["quantity"]
            record["last_allegro_stock"] = row["quantity"]
            record["updated_at"] = int(time.time())
            write_inventory(inventory)
            commands.append({"offer_id": row["offer_id"], "quantity": row["quantity"], "commandId": command_id, "result": result})
        return {"updated": len(commands), "commands": commands}

    if method == "POST" and path == "/api/inventory/stock/bulk":
        return route_api("POST", "/api/stock/bulk", query, body, headers, client_ip)

    if method == "GET" and path.startswith("/api/stock/commands/"):
        command_id = path.rsplit("/", 1)[-1]
        return allegro_get(f"/sale/offer-quantity-change-commands/{command_id}")

    if method == "GET" and path.startswith("/api/stock/tasks/"):
        command_id = path.rsplit("/", 1)[-1]
        return allegro_get(f"/sale/offer-quantity-change-commands/{command_id}/tasks", {"limit": 1000})

    raise ApiError(404, {"message": "Nie znaleziono endpointu."})


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        print("[%s] %s" % (self.log_date_time_string(), fmt % args))

    def send_json(self, status, payload, headers=None):
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def send_file(self, target, content_type):
        data = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Disposition", f'attachment; filename="{target.name}"')
        self.end_headers()
        self.wfile.write(data)

    def read_body(self):
        length = int(self.headers.get("Content-Length", "0"))
        if not length:
            return None
        raw = self.rfile.read(length).decode("utf-8")
        return json.loads(raw) if raw else None

    def serve_static(self, path):
        if path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        if path == "/":
            path = "/index.html"
        target = (PUBLIC / path.lstrip("/")).resolve()
        if not str(target).startswith(str(PUBLIC.resolve())) or not target.exists() or target.is_dir():
            self.send_error(404)
            return
        data = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(str(target))[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def handle_request(self):
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/allegro/labels/"):
            try:
                require_app_auth(self.headers)
                filename = parsed.path.rsplit("/", 1)[-1]
                target = (LABELS_DIR / filename).resolve()
                if not str(target).startswith(str(LABELS_DIR.resolve())) or not target.exists() or target.suffix.lower() != ".pdf":
                    self.send_error(404)
                    return
                self.send_file(target, "application/pdf")
            except ApiError as error:
                self.send_json(error.status or 502, {"error": error.payload})
            return
        if parsed.path.startswith("/api/"):
            try:
                response = route_api(
                    self.command,
                    parsed.path,
                    parse_qs(parsed.query),
                    self.read_body(),
                    self.headers,
                    self.client_address[0] if self.client_address else "local",
                )
                if isinstance(response, ApiResponse):
                    self.send_json(response.status, response.payload, response.headers)
                else:
                    self.send_json(200, response)
            except ApiError as error:
                self.send_json(error.status or 502, {"error": error.payload})
            except Exception as error:
                self.send_json(500, {"error": {"message": str(error)}})
            return
        self.serve_static(parsed.path)

    def do_GET(self):
        self.handle_request()

    def do_POST(self):
        self.handle_request()


def main():
    ensure_data_dir()
    threading.Thread(target=stock_monitor_loop, daemon=True).start()
    server = ThreadingHTTPServer(("127.0.0.1", 8765), Handler)
    print("Program działa: http://127.0.0.1:8765")
    print("Zatrzymanie: Ctrl+C")
    server.serve_forever()


if __name__ == "__main__":
    main()
