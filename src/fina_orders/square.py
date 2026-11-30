"""Read-only Square client: locations, catalog, stock, stock history, and daily net unit sales.

Only GET/search endpoints are called. The access token is held in memory,
sent in the Authorization header, and never logged or written.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Callable, Iterable, Mapping, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import data

SQUARE_VERSION = "2026-08-19"  # pinned to match fina's connector
DEFAULT_BASE_URL = "https://connect.squareup.com"
SKIPPED_LINE_TYPES = {"CUSTOM_AMOUNT", "GIFT_CARD"}
# Square documents TRANSFER as not accepted in this filter; transfer bodies that
# come back anyway are still read.
CHANGE_TYPES = ("PHYSICAL_COUNT", "ADJUSTMENT")
# The Square permission each call needs (docs/square-setup.md lists them). A
# personal access token has all of them; an OAuth token has what was granted.
PERMISSIONS = {
    "/v2/locations": "MERCHANT_PROFILE_READ",
    "/v2/catalog/search": "ITEMS_READ",
    "/v2/inventory/counts/batch-retrieve": "INVENTORY_READ",
    "/v2/inventory/changes/batch-retrieve": "INVENTORY_READ",
    "/v2/orders/search": "ORDERS_READ",
    "/v2/vendors/bulk-retrieve": "VENDOR_READ",
}

# (method, url, headers, body, timeout) -> (status, headers, body)
Transport = Callable[[str, str, Mapping[str, str], bytes | None, float], tuple[int, Mapping[str, str], bytes]]


class SquareError(RuntimeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def urllib_transport(method: str, url: str, headers: Mapping[str, str], body: bytes | None,
                     timeout: float) -> tuple[int, Mapping[str, str], bytes]:
    request = urllib.request.Request(url, data=body, headers=dict(headers), method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers or {}), exc.read()


class SquareClient:
    def __init__(self, token: str, *, base_url: str | None = None, transport: Transport = urllib_transport,
                 sleep: Callable[[float], None] = time.sleep, max_attempts: int = 5,
                 timeout: float = 60.0) -> None:
        if not token:
            raise SquareError("SQUARE_ACCESS_TOKEN is not set")
        self._token = token
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self._transport = transport
        self._sleep = sleep
        self._max_attempts = max_attempts
        self._timeout = timeout

    def __repr__(self) -> str:
        return f"SquareClient(base_url={self.base_url!r})"

    def request(self, method: str, path: str, body: Mapping[str, object] | None = None) -> dict:
        payload = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Square-Version": SQUARE_VERSION,
            "Accept": "application/json",
        }
        if payload is not None:
            headers["Content-Type"] = "application/json"
        for attempt in range(1, self._max_attempts + 1):
            last = attempt == self._max_attempts
            try:
                status, response_headers, raw = self._transport(
                    method, self.base_url + path, headers, payload, self._timeout)
            except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
                if last:
                    raise SquareError(f"could not reach Square for {method} {path}: "
                                      f"{exc.__class__.__name__}") from None
                self._sleep(min(16.0, 2.0 ** (attempt - 1)))
                continue
            if (status == 429 or 500 <= status <= 599) and not last:
                retry_after = {k.lower(): v for k, v in response_headers.items()}.get("retry-after")
                try:
                    delay = float(retry_after) if retry_after else 0.0
                except ValueError:
                    delay = 0.0
                self._sleep(max(delay, min(16.0, 2.0 ** (attempt - 1))))
                continue
            try:
                parsed = json.loads(raw or b"{}")
            except json.JSONDecodeError:
                parsed = {}
            if not isinstance(parsed, dict):
                parsed = {}
            errors = parsed.get("errors") or []
            if status >= 400 or errors:
                codes = ", ".join(
                    f"{e.get('code')}: {e.get('detail')}" for e in errors if isinstance(e, Mapping)
                ) or "no error detail"
                hint = ""
                if status == 403 and path in PERMISSIONS:
                    hint = (f". This token is not allowed to read this: it needs Square's "
                            f"{PERMISSIONS[path]} permission (see docs/square-setup.md)")
                elif status == 401:
                    hint = (". Square did not accept the token: it is wrong, expired or revoked, "
                            "or a sandbox token used against production (see docs/square-setup.md)")
                raise SquareError(f"Square {method} {path} failed (HTTP {status}): {codes}{hint}", status)
            return parsed
        raise AssertionError("unreachable")

    def _paged(self, path: str, body: Mapping[str, object], key: str) -> list[dict]:
        body = dict(body)
        results: list[dict] = []
        while True:
            response = self.request("POST", path, body)
            results.extend(obj for obj in response.get(key) or [] if isinstance(obj, Mapping))
            cursor = str(response.get("cursor") or "").strip()
            if not cursor:
                return results
            body["cursor"] = cursor

    def locations(self) -> list[dict]:
        return [loc for loc in self.request("GET", "/v2/locations").get("locations") or []
                if isinstance(loc, Mapping) and loc.get("id")]

    def catalog_objects(self) -> list[dict]:
        return self._paged("/v2/catalog/search", {
            "object_types": ["ITEM", "CATEGORY"],
            "include_deleted_objects": False,
            "include_related_objects": False,
            "limit": 1000,
        }, "objects")

    def vendor_names(self, vendor_ids: Sequence[str]) -> dict[str, str] | None:
        """Vendor id -> name. None when the token lacks VENDOR_READ (optional)."""
        names: dict[str, str] = {}
        for chunk in _chunks(list(vendor_ids), 100):
            try:
                response = self.request("POST", "/v2/vendors/bulk-retrieve", {"vendor_ids": list(chunk)})
            except SquareError as exc:
                if exc.status in (401, 403, 404):
                    return None
                raise
            for vendor_id, entry in (response.get("responses") or {}).items():
                vendor = entry.get("vendor") if isinstance(entry, Mapping) else None
                if isinstance(vendor, Mapping) and vendor.get("name"):
                    names[str(vendor_id)] = str(vendor["name"]).strip()
        return names

    def inventory_counts(self, variation_ids: Sequence[str], location_ids: Sequence[str]) -> dict[tuple[str, str], Decimal]:
        latest: dict[tuple[str, str], tuple[str, Decimal]] = {}
        for chunk in _chunks(list(variation_ids), 1000):
            counts = self._paged("/v2/inventory/counts/batch-retrieve", {
                "catalog_object_ids": list(chunk),
                "location_ids": list(location_ids),
                "states": ["IN_STOCK"],
                "limit": 1000,
            }, "counts")
            for count in counts:
                if count.get("state") != "IN_STOCK":
                    continue
                key = (str(count.get("catalog_object_id") or ""), str(count.get("location_id") or ""))
                stamp = str(count.get("calculated_at") or "")
                quantity = _decimal(count.get("quantity"))
                if quantity is not None and (key not in latest or stamp > latest[key][0]):
                    latest[key] = (stamp, quantity)
        return {key: value for key, (_, value) in latest.items()}

    def inventory_changes(self, location_ids: Sequence[str], updated_after: str) -> list[dict]:
        """Physical counts and adjustments at these locations since a time."""
        changes = self._paged("/v2/inventory/changes/batch-retrieve", {
            "location_ids": list(location_ids),
            "types": list(CHANGE_TYPES),
            "updated_after": updated_after,
            "limit": 1000,
        }, "changes")
        # A change served twice across pages must be walked back only once.
        unique: dict[str, dict] = {}
        for change in changes:
            body = next((change.get(k) for k in ("adjustment", "physical_count", "transfer")
                         if isinstance(change.get(k), Mapping)), {})
            unique.setdefault(str(body.get("id") or id(change)), change)
        return list(unique.values())

    def completed_orders(self, location_ids: Sequence[str], start_at: str, end_at: str) -> list[dict]:
        orders: dict[str, dict] = {}
        for chunk in _chunks(list(location_ids), 10):
            found = self._paged("/v2/orders/search", {
                "location_ids": list(chunk),
                "query": {
                    "filter": {
                        "date_time_filter": {"closed_at": {"start_at": start_at, "end_at": end_at}},
                        "state_filter": {"states": ["COMPLETED"]},
                    },
                    "sort": {"sort_field": "CLOSED_AT", "sort_order": "ASC"},
                },
                "limit": 1000,
                "return_entries": False,
            }, "orders")
            for order in found:
                if order.get("id"):
                    orders[str(order["id"])] = order
        return list(orders.values())


# ---------------------------------------------------------------- transforms

def _chunks(values: Sequence[str], size: int) -> Iterable[Sequence[str]]:
    for start in range(0, len(values), size):
        yield values[start:start + size]


def _decimal(value: object) -> Decimal | None:
    try:
        return Decimal(str(value).strip()) if value not in (None, "") else None
    except InvalidOperation:
        return None


def _amount(money: object) -> int | None:
    amount = money.get("amount") if isinstance(money, Mapping) else None
    return int(amount) if isinstance(amount, (int, float)) else None


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def _parse_time(text: object) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(text or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _rfc3339(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def category_levels(categories: Mapping[str, Mapping], category_id: str) -> tuple[str, str]:
    """(top-level name, next level name) for a category, walking parent_category.id."""
    path: list[str] = []
    seen: set[str] = set()
    current = category_id
    while current and current in categories and current not in seen:
        seen.add(current)
        info = categories[current].get("category_data") or {}
        path.append(str(info.get("name") or "").strip())
        parent = info.get("parent_category")
        current = str(parent.get("id") or "") if isinstance(parent, Mapping) else ""
    path.reverse()
    return (path[0] if path else "", path[1] if len(path) > 1 else "")


def catalog_rows(objects: Sequence[Mapping]) -> tuple[list[dict], dict[str, str]]:
    """Catalog CSV rows (vendor name blank) and variation id -> Square vendor id."""
    categories = {str(o["id"]): o for o in objects if o.get("type") == "CATEGORY" and o.get("id")}
    rows, vendor_ids = [], {}
    for obj in objects:
        item = obj.get("item_data") if obj.get("type") == "ITEM" else None
        if not isinstance(item, Mapping):
            continue
        ref = item.get("reporting_category") or {}
        first = (item.get("categories") or [{}])[0]
        category_id = str((ref.get("id") if isinstance(ref, Mapping) else "")
                          or (first.get("id") if isinstance(first, Mapping) else "")
                          or item.get("category_id") or "")
        top, sub = category_levels(categories, category_id)
        for variation in item.get("variations") or []:
            info = variation.get("item_variation_data") if isinstance(variation, Mapping) else None
            if not isinstance(info, Mapping) or not variation.get("id"):
                continue
            vendor_info = (info.get("vendor_information") or [{}])[0]
            vendor_info = vendor_info if isinstance(vendor_info, Mapping) else {}
            if vendor_info.get("vendor_id"):
                vendor_ids[str(variation["id"])] = str(vendor_info["vendor_id"])
            rows.append({
                "variation_id": str(variation["id"]),
                "sku": str(info.get("sku") or "").strip(),
                "item_name": str(item.get("name") or "").strip(),
                "variation_name": str(info.get("name") or "").strip(),
                "category": top,
                "subcategory": sub,
                "price": data.dollars(_amount(info.get("price_money"))),
                "square_vendor_name": str(vendor_info.get("vendor_name") or "").strip(),
                "square_unit_cost": data.dollars(_amount(vendor_info.get("unit_cost_money"))),
                "gtin": str(info.get("upc") or "").strip(),
            })
    rows.sort(key=lambda row: row["variation_id"])
    return rows, vendor_ids


def _counted_lines(lines: object) -> Iterable[tuple[str, Decimal]]:
    for line in lines or []:
        if not isinstance(line, Mapping) or not line.get("catalog_object_id"):
            continue  # custom amounts and unlinked lines carry no item
        if str(line.get("item_type") or "ITEM").upper() in SKIPPED_LINE_TYPES:
            continue
        quantity = _decimal(line.get("quantity"))
        if quantity is not None:
            yield str(line["catalog_object_id"]), quantity


def daily_sales(orders: Sequence[Mapping], zones: Mapping[str, ZoneInfo],
                keep: Callable[[str, date], bool]) -> list[dict]:
    """Net units per location-local day: sold line items minus returned ones."""
    totals: dict[tuple[date, str, str], Decimal] = defaultdict(Decimal)
    for order in orders:
        location = str(order.get("location_id") or "")
        closed = _parse_time(order.get("closed_at") or order.get("created_at"))
        if closed is None:
            continue
        day = closed.astimezone(zones.get(location, ZoneInfo("UTC"))).date()
        if not keep(location, day):
            continue
        for variation, quantity in _counted_lines(order.get("line_items")):
            totals[(day, location, variation)] += quantity
        for returned in order.get("returns") or []:
            if isinstance(returned, Mapping):
                for variation, quantity in _counted_lines(returned.get("return_line_items")):
                    totals[(day, location, variation)] -= abs(quantity)
    return [
        {"date": day.isoformat(), "location_id": location, "variation_id": variation,
         "units": data.decimal_text(units)}
        for (day, location, variation), units in sorted(totals.items()) if units != 0
    ]


def _change_events(change: Mapping) -> tuple[datetime | None, list[tuple[str, str, Decimal]], tuple[str, str] | None]:
    """When a change happened, its signed effects on IN_STOCK by (variation, location),
    and the (variation, location) it re-counts, if it is an IN_STOCK physical count."""
    kind = str(change.get("type") or "")
    body = change.get({"ADJUSTMENT": "adjustment", "TRANSFER": "transfer",
                       "PHYSICAL_COUNT": "physical_count"}.get(kind, ""))
    if not isinstance(body, Mapping):
        return None, [], None
    when = _parse_time(body.get("occurred_at") or body.get("created_at"))
    variation = str(body.get("catalog_object_id") or "")
    quantity = _decimal(body.get("quantity"))
    if when is None or not variation or quantity is None:
        return None, [], None
    if kind == "PHYSICAL_COUNT":
        recount = (variation, str(body.get("location_id") or ""))
        return when, [], (recount if body.get("state") == "IN_STOCK" else None)
    if kind == "TRANSFER":
        if body.get("state") != "IN_STOCK":
            return when, [], None
        return when, [(variation, str(body.get("from_location_id") or ""), -quantity),
                      (variation, str(body.get("to_location_id") or ""), quantity)], None
    # Since Square-Version 2026-07-15 a move between locations is an adjustment
    # whose from_location_id and to_location_id differ; each state is read at
    # its own location. A same-location IN_STOCK -> IN_STOCK move nets to zero.
    location = str(body.get("location_id") or "")
    source = str(body.get("from_location_id") or location)
    destination = str(body.get("to_location_id") or location)
    effects = []
    if body.get("from_state") == "IN_STOCK":
        effects.append((variation, source, -quantity))
    if body.get("to_state") == "IN_STOCK":
        effects.append((variation, destination, quantity))
    if len(effects) == 2 and source == destination:
        effects = []
    return when, effects, None


def stock_history(changes: Sequence[Mapping], counts: Mapping[tuple[str, str], Decimal],
                  zones: Mapping[str, ZoneInfo], first_day: Mapping[str, date],
                  last_day: Mapping[str, date]) -> tuple[list[dict], set[tuple[str, str]]]:
    """End-of-day IN_STOCK on hand per (variation, location, local date).

    Square serves the current count and the changes that led to it, so each
    day's close is found by walking back from now: undo every change at or
    after the next local midnight. A physical count on its own sets the
    quantity without saying what it was before, so days before the latest such
    count get no row; a count linked to an adjustment is walked through. Only locations in ``first_day`` are written, for dates from
    ``first_day`` to ``last_day``; a pair is written when it has a current
    count or any change. Returns the rows and the pairs cut off by a count.
    """
    # Some inventory systems (Thrive, for one) write a stock correction into
    # Square as an adjustment carrying the difference plus a physical count
    # restating the total, linked by the adjustment's physical_count_id. The
    # adjustment already says what changed, so that count is no cut-off.
    linked_counts = {
        str(change["adjustment"]["physical_count_id"])
        for change in changes
        if change.get("type") == "ADJUSTMENT" and isinstance(change.get("adjustment"), Mapping)
        and change["adjustment"].get("physical_count_id")
    }
    events: dict[tuple[str, str], list[tuple[datetime, int, Decimal]]] = defaultdict(list)
    for change in changes:
        when, effects, recount = _change_events(change)
        for variation, location, delta in effects:
            if location in first_day:
                events[(variation, location)].append((when, 0, delta))
        count = change.get("physical_count") if change.get("type") == "PHYSICAL_COUNT" else None
        if isinstance(count, Mapping) and str(count.get("id") or "") in linked_counts:
            continue
        if recount and recount[1] in first_day:
            events[recount].append((when, 1, Decimal(0)))
    pairs = {pair for pair in counts if pair[1] in first_day} | set(events)
    rows, cut_off = [], set()
    for variation, location in sorted(pairs, key=lambda pair: (pair[1], pair[0])):
        value = counts.get((variation, location), Decimal(0))
        pending = sorted(events.get((variation, location), []), key=lambda e: e[0], reverse=True)
        zone = zones.get(location, ZoneInfo("UTC"))
        index, day, pair_rows = 0, last_day[location], []
        while day >= first_day[location]:
            close = datetime.combine(day + timedelta(days=1), datetime.min.time(), tzinfo=zone)
            while index < len(pending) and pending[index][0] >= close:
                _, recount, delta = pending[index]
                if recount:
                    break
                value -= delta
                index += 1
            if index < len(pending) and pending[index][0] >= close:
                cut_off.add((variation, location))
                break  # a physical count: earlier closes are unknown
            pair_rows.append({"date": day.isoformat(), "location_id": location,
                              "variation_id": variation, "on_hand": data.decimal_text(value)})
            day -= timedelta(days=1)
        rows += reversed(pair_rows)
    return rows, cut_off


def _display_name(row: Mapping[str, str]) -> str:
    variation = row["variation_name"]
    if not variation or variation.casefold() == "regular":
        return row["item_name"]
    return f"{row['item_name']} - {variation}"


def pull(client: SquareClient, out_dir: Path, *, days: int = 168, now: datetime | None = None) -> dict[str, object]:
    """Write locations, catalog, sales, stock CSVs (and starter templates) to out_dir.

    Sales cover the last ``days`` complete local days at each location,
    ending yesterday; today's partial sales are left out.
    """
    now = now or datetime.now(timezone.utc)
    locations = client.locations()
    zones = {str(loc["id"]): _zone(str(loc.get("timezone") or "")) for loc in locations}
    location_ids = sorted(zones)
    _, roles = data.read_locations(out_dir / "locations.csv")  # keep the roles you set
    today = {location: now.astimezone(zone).date() for location, zone in zones.items()}

    catalog, vendor_ids = catalog_rows(client.catalog_objects())
    notes: list[str] = []
    if vendor_ids:
        names = client.vendor_names(sorted(set(vendor_ids.values())))
        if names is None:
            notes.append("vendor names not read (token lacks VENDOR_READ); add that permission and "
                         "pull again, or fill vendor in items.csv")
        else:
            for row in catalog:
                vendor_id = vendor_ids.get(row["variation_id"])
                if vendor_id and not row["square_vendor_name"]:
                    row["square_vendor_name"] = names.get(vendor_id, "")

    # Changes first, then counts, so every change walked back is in the count.
    changes = client.inventory_changes(location_ids, _rfc3339(now - timedelta(days=days + 3))) if catalog else []
    counts = client.inventory_counts([row["variation_id"] for row in catalog], location_ids) if catalog else {}
    stores = [location for location in location_ids if roles.get(location) not in ("warehouse", "ignore")]
    # One extra day before the sales window: the first day's exposure needs the close before it.
    history, cut_off = stock_history(
        changes, counts, zones, {loc: today[loc] - timedelta(days=days + 1) for loc in stores},
        {loc: today[loc] - timedelta(days=1) for loc in stores})
    if cut_off:
        notes.append(f"{len(cut_off)} item-store pairs had a Square physical count in the window; "
                     "their stock history starts at the latest count")

    def keep(location: str, day: date) -> bool:
        return today[location] - timedelta(days=days) <= day < today[location]

    orders = client.completed_orders(location_ids, _rfc3339(now - timedelta(days=days + 2)), _rfc3339(now))
    sales = daily_sales(orders, zones, keep)

    out_dir.mkdir(parents=True, exist_ok=True)
    data.write_csv(out_dir / "locations.csv", data.LOCATIONS_FIELDS, [
        {"location_id": loc["id"], "name": loc.get("name", ""), "timezone": loc.get("timezone", ""),
         "role": roles.get(str(loc["id"]), "store")}
        for loc in sorted(locations, key=lambda loc: str(loc["id"]))])
    data.write_csv(out_dir / "catalog.csv", data.CATALOG_FIELDS, catalog)
    data.write_csv(out_dir / "sales.csv", data.SALES_FIELDS, sales)
    data.write_csv(out_dir / "stock.csv", data.STOCK_FIELDS, [
        {"location_id": location, "variation_id": variation, "on_hand": data.decimal_text(quantity)}
        for (variation, location), quantity in sorted(counts.items(), key=lambda kv: (kv[0][1], kv[0][0]))])
    data.write_csv(out_dir / "stock_history.csv", data.STOCK_HISTORY_FIELDS, history)

    written = ["locations.csv", "catalog.csv", "sales.csv", "stock.csv", "stock_history.csv"]
    if not (out_dir / "items.csv").exists():
        data.write_csv(out_dir / "items.csv", data.ITEMS_FIELDS, [
            {"variation_id": row["variation_id"], "sku": row["sku"], "name": _display_name(row),
             "vendor": row["square_vendor_name"], "unit_cost": row["square_unit_cost"], "case_pack": ""}
            for row in catalog])
        written.append("items.csv")
    if not (out_dir / "vendors.csv").exists():
        vendors = sorted({row["square_vendor_name"] for row in catalog if row["square_vendor_name"]},
                         key=str.casefold)
        data.write_csv(out_dir / "vendors.csv", data.VENDORS_FIELDS, [{"vendor": name} for name in vendors])
        written.append("vendors.csv")
    return {"written": written, "locations": len(locations), "variations": len(catalog),
            "orders": len(orders), "sales_rows": len(sales), "stock_rows": len(counts),
            "stock_history_rows": len(history), "notes": notes}
