"""
Stock used by sales. A sale line is turned into raw materials through recipes:

    menu item line  -> that size's recipe x quantity
    deal line       -> every component's recipe x component quantity x deal quantity

Wok & Bun's menu is the sum of Cor's and Shangyaki's, so recipes are written ONCE, on the Wok & Bun menu
(RecipeLine / DealComponent). Cor and Shangyaki have their own menu tables, so a Cor / Shangyaki line is matched to
the Wok & Bun dish with the same name and size (and a deal to the Wok & Bun deal with the same name) and uses that
recipe. ExtraRecipeLine / ExtraDealComponent are only an optional per-restaurant override: if one exists for a dish
it wins. All three restaurants share the same raw materials and the same stock ledger.

Items or deals with no recipe use nothing (they simply have no stock tracking yet).
Deduct and reverse are idempotent: they look at the ledger, so a retried request,
a double click or a re-delivered sync can never take stock out twice or put it back twice.
Inventory trouble must never lose a sale, so callers use `safely`.
"""
import logging
from collections import defaultdict
from decimal import Decimal

from django.apps import apps
from django.db import transaction
from django.db.models import OuterRef, Subquery

from .models import (DealComponent, ExtraDealComponent, ExtraRecipeLine, PurchaseInvoice, RawMaterial, RecipeLine,
                     StockMovement)
from .services import add_movement

log = logging.getLogger(__name__)
MAIN = "woknbun"
EXTRA_RESTAURANTS = ("cor", "shangyaki")
REF = "pos_order"                     # Wok & Bun's ledger reference (kept as is: existing history uses it)


def restaurant_of(order):
    """Which restaurant an order row belongs to, from the app its model lives in."""
    app = order._meta.app_label
    return app if app in EXTRA_RESTAURANTS else MAIN


def ref_for(restaurant):
    """Ledger reference_type. Order ids repeat across restaurants, so each restaurant needs its own."""
    return REF if restaurant == MAIN else f"{restaurant}_order"


def latest_cost_map():
    """{material_id: latest purchase cost per stock unit}, ignoring voided invoices."""
    last = (StockMovement.objects.filter(
        material=OuterRef("pk"), movement_type="purchase", reference_type="purchase_invoice",
        reference_id__in=PurchaseInvoice.objects.filter(status="posted").values("id"))
        .order_by("-created_at", "-id").values("unit_cost")[:1])
    return {m.pk: m.c for m in RawMaterial.objects.annotate(c=Subquery(last)) if m.c is not None}


def recipes_for(price_ids, restaurant=MAIN):
    out = defaultdict(list)
    if restaurant == MAIN:
        rows = RecipeLine.objects.filter(price_id__in=set(price_ids))
    else:
        rows = ExtraRecipeLine.objects.filter(restaurant=restaurant, price_id__in=set(price_ids))
    for r in rows:
        out[r.price_id].append((r.material_id, r.quantity))
    return out


def deal_recipe(deal_ids, restaurant=MAIN):
    """{deal_id: [(price_id, count)]}"""
    out = defaultdict(list)
    if restaurant == MAIN:
        rows = DealComponent.objects.filter(deal_id__in=set(deal_ids))
    else:
        rows = ExtraDealComponent.objects.filter(restaurant=restaurant, deal_id__in=set(deal_ids))
    for c in rows:
        out[c.deal_id].append((c.price_id, c.quantity))
    return out


def _norm(text):
    return " ".join((text or "").lower().split())


def main_price_map(restaurant, price_ids):
    """{Cor/Shangyaki price_id: Wok & Bun price_id}, matched on dish name + size label (case and spacing ignored).
    If the size label differs but the Wok & Bun dish has only one size, the name alone is enough."""
    from menu.models import MenuItemPrice
    price_ids = set(price_ids)
    if not price_ids or restaurant == MAIN:
        return {}
    Price = apps.get_model(restaurant, "MenuItemPrice")
    mine = {p.pk: (_norm(p.menu_item.name), _norm(p.label))
            for p in Price.objects.filter(pk__in=price_ids).select_related("menu_item")}
    by_key, by_name = {}, defaultdict(list)
    for p in MenuItemPrice.objects.select_related("menu_item"):
        key = (_norm(p.menu_item.name), _norm(p.label))
        by_key.setdefault(key, p.pk)
        by_name[key[0]].append(p.pk)
    out = {}
    for pid, key in mine.items():
        if key in by_key:
            out[pid] = by_key[key]
        elif len(by_name.get(key[0], [])) == 1:
            out[pid] = by_name[key[0]][0]
    return out


def main_deal_map(restaurant, deal_ids):
    """{Cor/Shangyaki deal_id: Wok & Bun deal_id}, matched on deal name."""
    from menu.models import Deal
    deal_ids = set(deal_ids)
    if not deal_ids or restaurant == MAIN:
        return {}
    mine = {d.pk: _norm(d.name) for d in apps.get_model(restaurant, "Deal").objects.filter(pk__in=deal_ids)}
    main = {}
    for d in Deal.objects.all():
        main.setdefault(_norm(d.name), d.pk)
    return {did: main[n] for did, n in mine.items() if n in main}


def needs_for_items(items, restaurant=MAIN):
    """items: iterable of (price_id|None, deal_id|None, quantity). Returns {material_id: stock-unit quantity}.
    For Cor / Shangyaki the ids are that restaurant's; they are resolved to the Wok & Bun recipes (see module doc)."""
    items = list(items)
    # 1. flatten deals into (space, price_id, count); `space` says whose menu the price id belongs to
    own_deals = deal_recipe([d for _, d, _ in items if d], restaurant)
    fallback = main_deal_map(restaurant, [d for _, d, _ in items if d and d not in own_deals])
    main_deals = deal_recipe(fallback.values(), MAIN)
    lines = []
    for price_id, deal_id, quantity in items:
        if price_id:
            lines.append((restaurant, price_id, quantity))
        elif deal_id in own_deals:
            lines += [(restaurant, p, c * quantity) for p, c in own_deals[deal_id]]
        elif deal_id in fallback:
            lines += [(MAIN, p, c * quantity) for p, c in main_deals.get(fallback[deal_id], [])]
    # 2. a price uses its own override recipe if it has one, otherwise the matching Wok & Bun recipe
    mine = [p for sp, p, _ in lines if sp == restaurant and restaurant != MAIN]
    own = recipes_for(mine, restaurant) if mine else {}
    pmap = main_price_map(restaurant, [p for p in mine if p not in own])
    main_ids = [p for sp, p, _ in lines if sp == MAIN] + list(pmap.values())
    main_recipes = recipes_for(main_ids, MAIN)
    need = defaultdict(Decimal)
    for sp, price_id, count in lines:
        if sp == MAIN:
            rows = main_recipes.get(price_id, [])
        elif price_id in own:
            rows = own[price_id]
        else:
            rows = main_recipes.get(pmap.get(price_id), [])
        for mid, q in rows:
            need[mid] += q * count
    return need


def _order_needs(order):
    return needs_for_items(((i.price_id, i.deal_id, i.quantity) for i in order.items.all()), restaurant_of(order))


def _rows(order, movement_type):
    return list(StockMovement.objects.filter(reference_type=ref_for(restaurant_of(order)), reference_id=order.pk,
                                             movement_type=movement_type))


def _label(order):
    r = restaurant_of(order)
    return f"Order #{order.pk}" if r == MAIN else f"{r.title()} order #{order.pk}"


def deduct_for_sale(order, user=None):
    """Take the order's ingredients out of stock, once. Returns True if it did."""
    if _rows(order, "sale"):
        return False
    need = _order_needs(order)
    if not need:
        return False
    costs = latest_cost_map()
    materials = RawMaterial.objects.in_bulk(list(need))
    for mid, q in need.items():
        add_movement(materials[mid], -q, "sale", user, unit_cost=costs.get(mid), ref=(ref_for(restaurant_of(order)), order.pk), note=_label(order))
    return True


def reverse_for_sale(order, user=None):
    """Put back exactly what this order took, once. Returns True if it did."""
    sold = _rows(order, "sale")
    if not sold or _rows(order, "sale_reversal"):
        return False
    for row in sold:
        add_movement(row.material, -row.quantity, "sale_reversal", user, unit_cost=row.unit_cost,
                     ref=(ref_for(restaurant_of(order)), order.pk), note=f"{_label(order)} reversed")
    return True


def safely(fn, order, user=None):
    """Run fn in its own savepoint; a failure is logged and never stops the sale itself."""
    try:
        with transaction.atomic():
            return fn(order, user)
    except Exception:
        log.exception("Stock update failed for order %s", getattr(order, "pk", None))
        return False
