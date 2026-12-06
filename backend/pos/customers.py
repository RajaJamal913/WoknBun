"""
Customer queries for the POS: search, profile, stats, history.

"Spent" and "orders" count SETTLED sales only (so refunded and cancelled orders
never inflate a customer's numbers) - the same net basis the reports use.
"""
from datetime import datetime, timezone as dt_timezone
from decimal import Decimal

from django.db.models import Count, DecimalField, F, IntegerField, Max, Min, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce, Greatest

import cor.models as cor_models
import shangyaki.models as shangyaki_models
from accounts.models import Customer
from accounts.phone import search_digits
from orders.models import Order as WebOrder
from .models import Order as Sale, OrderItem

ZERO = Decimal("0.00")
NEVER = datetime(1970, 1, 1, tzinfo=dt_timezone.utc)
LIST_LIMIT = 30
HISTORY_LIMIT = 50


def _money(v):
    return str(Decimal(v or 0).quantize(ZERO))


# Every restaurant a customer can buy from: (name on screen, Order model, Order item model, statuses that count as paid).
# Wok & Bun's website orders become POS sales once accepted, so its paid status is just "settled". Cor and
# Shangyaki keep website and counter orders in one table, so a delivered website order counts as paid too.
RESTAURANTS = [
    ("Wok & Bun", Sale, OrderItem, ("settled",)),
    ("Cor", cor_models.Order, cor_models.OrderItem, ("settled", "delivered")),
    ("Shangyaki", shangyaki_models.Order, shangyaki_models.OrderItem, ("settled", "delivered")),
]


def _per_customer(model, statuses, agg):
    """A correlated subquery: one aggregate over this customer's paid orders in one restaurant.
    (Subqueries, not joins: joining three order tables at once would multiply every count.)"""
    return Subquery(model.objects.filter(customer=OuterRef("pk"), status__in=statuses)
                    .order_by().values("customer").annotate(x=agg).values("x"))


def with_stats(qs):
    """Paid orders, total spent and last order, added up across Wok & Bun, Cor and Shangyaki."""
    n, t = [], []
    last = []
    for i, (_name, model, _item, statuses) in enumerate(RESTAURANTS):
        qs = qs.annotate(**{
            f"_n{i}": Coalesce(_per_customer(model, statuses, Count("id")), Value(0), output_field=IntegerField()),
            f"_t{i}": Coalesce(_per_customer(model, statuses, Sum("grand_total")), Value(ZERO), output_field=DecimalField()),
            f"_l{i}": _per_customer(model, statuses, Max("created_at")),
        })
        n.append(F(f"_n{i}")); t.append(F(f"_t{i}"))
        last.append(Coalesce(F(f"_l{i}"), Value(NEVER)))   # Greatest() of a NULL is NULL on SQLite, so use a stand-in date
    return qs.annotate(
        orders_count=sum(n[1:], n[0]),
        total_spent=sum(t[1:], t[0]),
        last_order_at=Greatest(*last),   # NEVER here means "no paid order anywhere"; summary() turns it back into null
    )


def search(query):
    qs = with_stats(Customer.objects.all())
    query = (query or "").strip()
    if query:
        cond = Q(full_name__icontains=query) | Q(email__icontains=query)
        digits = search_digits(query)
        if len(digits) >= 3:
            cond |= Q(phone__contains=digits) | Q(alt_phone__contains=digits)
        return qs.filter(cond).order_by("full_name")[:LIST_LIMIT]
    return qs.order_by(F("last_order_at").desc(nulls_last=True), "-created_at")[:LIST_LIMIT]


def summary(c):
    """One row of a list. `c` must come from with_stats()."""
    return {
        "id": c.id, "full_name": c.full_name, "phone": c.phone or "", "email": c.email,
        "has_account": c.has_account,
        "orders_count": c.orders_count, "total_spent": _money(c.total_spent),
        "last_order_at": c.last_order_at.isoformat() if c.last_order_at and c.last_order_at > NEVER else None,
    }


def _items_text(items):
    def one(i):
        size = f" ({i.size_label})" if i.size_label and i.size_label != "Regular" else ""
        return f"{i.quantity}x {i.item_name}{size}"
    return ", ".join(one(i) for i in items)


def detail(customer_id):
    c = with_stats(Customer.objects.filter(pk=customer_id)).first()
    if c is None:
        return None
    # Wok & Bun: a sale belongs to this customer if it is linked to them directly (counter orders) OR through the
    # website order it came from, so an older sale that was never linked directly still shows up.
    # Cor / Shangyaki keep website and counter orders in one table, linked directly.
    def mine_in(model):
        return Q(customer=c) | Q(online_order__customer=c) if model is Sale else Q(customer=c)

    paid_n, paid_total, first, last = 0, ZERO, None, None
    fav = {}
    rows = []
    for name, model, item_model, statuses in RESTAURANTS:
        mine = mine_in(model)
        sold = model.objects.filter(mine, status__in=statuses).aggregate(
            n=Count("id"), total=Sum("grand_total"), first=Min("created_at"), last=Max("created_at"))
        paid_n += sold["n"]
        paid_total += sold["total"] or ZERO
        if sold["first"] and (first is None or sold["first"] < first):
            first = sold["first"]
        if sold["last"] and (last is None or sold["last"] > last):
            last = sold["last"]

        # Favourites are counted per dish, so the same dish bought at two restaurants adds up.
        order_in = {"order__" + k: v for k, v in {"status__in": statuses}.items()}
        item_filter = (Q(order__customer=c) | Q(order__online_order__customer=c)) if model is Sale else Q(order__customer=c)
        for r in (item_model.objects.filter(item_filter, **order_in)
                  .values("item_name", "size_label").annotate(q=Sum("quantity"))):
            key = (r["item_name"], r["size_label"])
            fav[key] = fav.get(key, 0) + r["q"]

        qs = model.objects.filter(mine).prefetch_related("items")
        qs = qs.select_related("online_order") if model is Sale else qs
        for s in qs.order_by("-created_at")[:HISTORY_LIMIT]:
            if model is Sale:
                address = s.online_order.address_line if s.online_order else ""
            else:
                address = s.address_line
            rows.append({"kind": "sale", "restaurant": name, "id": s.id, "when": s.created_at, "type": s.order_type,
                         "status": s.status, "total": _money(s.grand_total), "items": _items_text(s.items.all()),
                         "address": address})

    avg = (Decimal(paid_total) / paid_n) if paid_n else ZERO
    favourites = [{"item_name": k[0], "size_label": k[1], "quantity": q}
                  for k, q in sorted(fav.items(), key=lambda kv: (-kv[1], kv[0][0]))[:3]]

    # Delivery addresses: from the website orders of every restaurant.
    addr = {}
    for model in (WebOrder, cor_models.Order, shangyaki_models.Order):
        qs = model.objects.filter(customer=c).exclude(address_line="")
        if model is not WebOrder:
            qs = qs.filter(source="web")
        for r in qs.values("address_line").annotate(last=Max("created_at"), n=Count("id")):
            key = r["address_line"].strip().lower()
            cur = addr.get(key)
            if cur:
                cur["orders"] += r["n"]
                cur["last"] = max(cur["last"], r["last"])
            else:
                addr[key] = {"address_line": r["address_line"], "last": r["last"], "orders": r["n"]}
    addresses = [{"address_line": a["address_line"], "last_used": a["last"].isoformat(), "orders": a["orders"]}
                 for a in sorted(addr.values(), key=lambda a: a["last"], reverse=True)[:5]]

    # Wok & Bun website orders that never became a sale (still waiting, or turned down)
    for w in WebOrder.objects.filter(customer=c, pos_order__isnull=True).prefetch_related("items").order_by("-created_at")[:HISTORY_LIMIT]:
        rows.append({"kind": "website", "restaurant": "Wok & Bun", "id": w.id, "when": w.created_at, "type": "online",
                     "status": w.status, "total": _money(w.grand_total), "items": _items_text(w.items.all()),
                     "address": w.address_line})
    rows.sort(key=lambda r: r["when"], reverse=True)
    for r in rows:
        r["when"] = r["when"].isoformat()
    sold = {"first": first, "last": last}
    orders_count, total_spent = paid_n, paid_total

    return {
        "id": c.id, "full_name": c.full_name, "phone": c.phone or "", "alt_phone": c.alt_phone, "email": c.email,
        "notes": c.notes, "created_at": c.created_at.isoformat(),
        "has_account": c.has_account, "account_created_at": c.account_created_at.isoformat() if c.account_created_at else None,
        "last_login_at": c.last_login_at.isoformat() if c.last_login_at else None,
        "stats": {
            "orders_count": orders_count, "total_spent": _money(total_spent), "avg_order": _money(avg),
            "first_order_at": sold["first"].isoformat() if sold["first"] else None,
            "last_order_at": sold["last"].isoformat() if sold["last"] else None,
        },
        "favourites": favourites, "addresses": addresses, "orders": rows[:HISTORY_LIMIT],
    }