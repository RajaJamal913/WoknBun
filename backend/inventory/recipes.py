"""Recipes (what a menu item size uses) and deal contents (which items a deal contains), with their cost."""
from decimal import Decimal

from django.apps import apps
from django.db import transaction
from rest_framework import serializers

from menu.models import Deal, MenuItem, MenuItemPrice
from menu.pricing import money
from .consumption import EXTRA_RESTAURANTS, MAIN, latest_cost_map, main_deal_map, main_price_map
from .models import DealComponent, ExtraDealComponent, ExtraRecipeLine, RawMaterial, RecipeLine
from .reports import _m, _q

ZERO = Decimal("0")
RESTAURANTS = (MAIN,) + tuple(EXTRA_RESTAURANTS)


def menu_models(restaurant=MAIN):
    """(MenuItem, MenuItemPrice, Deal) of one restaurant. Cor and Shangyaki have their own tables."""
    if restaurant == MAIN:
        return MenuItem, MenuItemPrice, Deal
    return tuple(apps.get_model(restaurant, n) for n in ("MenuItem", "MenuItemPrice", "Deal"))


class RecipeLineInput(serializers.Serializer):
    material = serializers.PrimaryKeyRelatedField(queryset=RawMaterial.objects.all())
    quantity = serializers.DecimalField(max_digits=12, decimal_places=3, min_value=Decimal("0.001"), max_value=Decimal("999999"))


class RecipeInput(serializers.Serializer):
    lines = RecipeLineInput(many=True, max_length=60)

    def validate_lines(self, lines):
        ids = [l["material"].pk for l in lines]
        if len(ids) != len(set(ids)):
            raise serializers.ValidationError("Each raw material can appear only once. Add the amounts together.")
        for l in lines:
            if not l["material"].is_active:
                raise serializers.ValidationError(f"{l['material'].name} is retired. Un-retire it or remove it from the recipe.")
        return lines


def deal_contents_input(restaurant=MAIN):
    """Serializer for a deal's contents, checking the sizes against THAT restaurant's menu."""
    prices = menu_models(restaurant)[1].objects.select_related("menu_item")

    class DealComponentInput(serializers.Serializer):
        price = serializers.PrimaryKeyRelatedField(queryset=prices)
        quantity = serializers.IntegerField(min_value=1, max_value=99)

    class DealContentsInput(serializers.Serializer):
        components = DealComponentInput(many=True, max_length=40)

        def validate_components(self, comps):
            ids = [c["price"].pk for c in comps]
            if len(ids) != len(set(ids)):
                raise serializers.ValidationError("Each menu item size can appear only once. Raise its quantity instead.")
            return comps

    return DealContentsInput


DealContentsInput = deal_contents_input(MAIN)


@transaction.atomic
def set_recipe(price, lines, restaurant=MAIN):
    if restaurant == MAIN:
        RecipeLine.objects.filter(price=price).delete()
        RecipeLine.objects.bulk_create([RecipeLine(price=price, material=l["material"], quantity=l["quantity"]) for l in lines])
    else:
        ExtraRecipeLine.objects.filter(restaurant=restaurant, price_id=price.pk).delete()
        ExtraRecipeLine.objects.bulk_create([ExtraRecipeLine(restaurant=restaurant, price_id=price.pk, material=l["material"],
                                                             quantity=l["quantity"]) for l in lines])


@transaction.atomic
def set_deal_contents(deal, comps, restaurant=MAIN):
    if restaurant == MAIN:
        DealComponent.objects.filter(deal=deal).delete()
        DealComponent.objects.bulk_create([DealComponent(deal=deal, price=c["price"], quantity=c["quantity"]) for c in comps])
    else:
        ExtraDealComponent.objects.filter(restaurant=restaurant, deal_id=deal.pk).delete()
        ExtraDealComponent.objects.bulk_create([ExtraDealComponent(restaurant=restaurant, deal_id=deal.pk, price_id=c["price"].pk,
                                                                   quantity=c["quantity"]) for c in comps])


def _cost_block(sell_price, cost, complete):
    if cost is None:
        return {"cost": None, "margin": None, "margin_pct": None, "cost_complete": False}
    margin = Decimal(sell_price) - cost
    pct = (margin / Decimal(sell_price) * 100).quantize(Decimal("0.1")) if Decimal(sell_price) else None
    return {"cost": _m(cost), "margin": _m(margin), "margin_pct": None if pct is None else str(pct), "cost_complete": complete}


def overview(restaurant=MAIN):
    """
    Everything the Recipes screen needs in one call, for one restaurant's menu.
    Cor / Shangyaki dishes show the Wok & Bun recipe they are matched to ("inherited") unless they have their own override.
    """
    Item, Price, DealModel = menu_models(restaurant)
    extra = restaurant != MAIN
    costs = latest_cost_map()

    main_lines = {}                                    # Wok & Bun price id -> recipe rows
    for r in RecipeLine.objects.select_related("material"):
        main_lines.setdefault(r.price_id, []).append(r)
    own_lines = {}                                     # this restaurant's own override rows (Cor / Shangyaki only)
    if extra:
        for r in ExtraRecipeLine.objects.filter(restaurant=restaurant).select_related("material"):
            own_lines.setdefault(r.price_id, []).append(r)
        all_price_ids = list(Price.objects.values_list("pk", flat=True))
        pmap = main_price_map(restaurant, [p for p in all_price_ids if p not in own_lines])
    else:
        pmap = {}

    def effective(price_id):
        """(rows, inherited) for a price id of THIS restaurant's menu."""
        if price_id in own_lines:
            return own_lines[price_id], False
        if extra:
            return main_lines.get(pmap.get(price_id), []), True
        return main_lines.get(price_id, []), False

    def cost_of(rows):
        """(cost, complete) of one serving. cost is None with no recipe, or when none of its ingredients was ever bought."""
        if not rows:
            return None, False
        total, complete, known = ZERO, True, False
        for r in rows:
            c = costs.get(r.material_id)
            if c is None:
                complete = False
            else:
                known = True
                total += r.quantity * c
        return (total if known else None), complete

    items = []
    for item in Item.objects.select_related("category").prefetch_related("prices").order_by("category__order", "order", "name"):
        sizes = []
        for p in item.prices.all():
            rows, inherited = effective(p.pk)
            cost, complete = cost_of(rows)
            sizes.append({
                "price_id": p.pk, "label": p.label, "price": _m(p.price), "has_recipe": bool(rows),
                "inherited": bool(rows) and inherited,            # recipe comes from the matching Wok & Bun dish
                "lines": [{"material": r.material_id, "material_name": r.material.name, "stock_unit": r.material.stock_unit,
                           "quantity": _q(r.quantity)} for r in rows],
                **_cost_block(p.price, cost, complete),
            })
        items.append({"id": item.pk, "name": item.name, "category": item.category.name, "is_active": item.is_active, "sizes": sizes})

    # deals: [(space, price_id, quantity)] where space says which menu the price id belongs to
    comps_by_deal = {}
    if extra:
        own_deals = {}
        for c in ExtraDealComponent.objects.filter(restaurant=restaurant):
            own_deals.setdefault(c.deal_id, []).append((restaurant, c.price_id, c.quantity))
        fallback = main_deal_map(restaurant, [d for d in DealModel.objects.values_list("pk", flat=True) if d not in own_deals])
        main_comps = {}
        for c in DealComponent.objects.filter(deal_id__in=set(fallback.values())):
            main_comps.setdefault(c.deal_id, []).append((MAIN, c.price_id, c.quantity))
        for deal_id in DealModel.objects.values_list("pk", flat=True):
            comps_by_deal[deal_id] = own_deals.get(deal_id) or main_comps.get(fallback.get(deal_id), [])
    else:
        for c in DealComponent.objects.all():
            comps_by_deal.setdefault(c.deal_id, []).append((MAIN, c.price_id, c.quantity))
    names = {(restaurant, p.pk): (p.menu_item.name, p.label) for p in Price.objects.select_related("menu_item")}
    if extra:
        names.update({(MAIN, p.pk): (p.menu_item.name, p.label) for p in MenuItemPrice.objects.select_related("menu_item")})

    deals = []
    for deal in DealModel.objects.order_by("order", "id"):
        comps, total, complete, any_recipe = [], ZERO, True, False
        for space, price_id, quantity in comps_by_deal.get(deal.pk, []):
            rows = main_lines.get(price_id, []) if space == MAIN else effective(price_id)[0]
            pc, pcomplete = cost_of(rows)
            if pc is None:
                complete = False                       # no recipe, or nothing priced yet: the cost is understated
            else:
                any_recipe = True
                total += pc * quantity
                complete = complete and pcomplete
            item_name, size_label = names.get((space, price_id), ("(removed item)", ""))
            comps.append({"price_id": price_id, "item_name": item_name, "size_label": size_label,
                          "quantity": quantity, "has_recipe": bool(rows), "own_menu": space == restaurant})
        deals.append({"id": deal.pk, "name": deal.name, "price": _m(deal.price), "is_active": deal.is_active,
                      "components": comps, "has_items": bool(comps),
                      **_cost_block(deal.price, total if any_recipe else None, complete and bool(comps))})

    sizes_all = [s for i in items if i["is_active"] for s in i["sizes"]]
    return {
        "restaurant": restaurant,
        "items": items, "deals": deals,
        "coverage": {"sizes": len(sizes_all), "with_recipe": sum(1 for s in sizes_all if s["has_recipe"])},
    }
