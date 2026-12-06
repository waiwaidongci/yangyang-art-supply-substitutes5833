"""Enumerate and score feasible substitution packages with exact integer stock accounting."""
from collections import Counter
from dataclasses import dataclass, field
from heapq import nsmallest

from . import requirements


MAX_SEARCH_STATES = 120_000
MAX_PACKS_PER_LINE = 16
MAX_LINE_OFFERS = 14


@dataclass
class Search:
    limit: int = MAX_SEARCH_STATES
    visited: int = 0
    rejected: Counter = field(default_factory=Counter)

    def tick(self):
        self.visited += 1
        if self.visited > self.limit:
            raise ValueError("Search exceeds the supported limit; narrow suppliers or material properties")


def line_options(line, options, budget, search):
    minimum = line["quantity"]
    maximum = minimum + line["max_extra"]
    if len(options) > MAX_LINE_OFFERS:
        raise ValueError("Too many offers for one material; narrow the request")
    planned = [(offer, requirements.preference_cost(line, offer)) for offer in options]
    if not can_fill(line, options, budget, search):
        return []
    size_by_offer = {item["offer"]: item["pack_size"] for item in options}
    results = []

    def fill(index, amount, cents, missing, pack_count, allocations):
        search.tick()
        if amount >= minimum:
            if any(amount - size_by_offer[offer] >= minimum for offer, _ in allocations):
                search.rejected["redundant-pack"] += 1
                return
            results.append({"line": line["line"], "quantity": amount, "extra": amount - minimum,
                            "subtotal_cents": cents, "preference_penalty": missing, "takes": tuple(allocations)})
            return
        for position in range(index, len(planned)):
            offer, penalty = planned[position]
            size = offer["pack_size"]
            maximum_packs = min(offer["available"], (maximum - amount) // size,
                                (budget - cents) // offer["pack_cents"], MAX_PACKS_PER_LINE - pack_count)
            for count in range(1, maximum_packs + 1):
                next_amount = amount + size * count
                fill(position + 1, next_amount, cents + count * offer["pack_cents"],
                     missing + penalty * size * count, pack_count + count,
                     allocations + [(offer["offer"], count)])

    fill(0, 0, 0, 0, 0, [])
    return sorted(results, key=lambda row: (row["subtotal_cents"], row["preference_penalty"], row["extra"], row["takes"]))


def can_fill(line, options, budget, search):
    maximum = line["quantity"] + line["max_extra"]
    pool = []
    for offer in options:
        size = offer["pack_size"]
        count = min(offer["available"], budget // offer["pack_cents"], maximum // size, MAX_PACKS_PER_LINE)
        pool.extend([size] * count)
    if sum(nsmallest(MAX_PACKS_PER_LINE, pool, key=lambda size: -size)) < line["quantity"]:
        search.rejected["insufficient-line-packs"] += 1
        return False
    return True


def eligible(profile, inventory, search):
    allowed = set(profile["supplier_allow"])
    result = {}
    for line in profile["lines"]:
        matches = []
        for offer in inventory.values():
            if allowed and offer["supplier"] not in allowed:
                continue
            blockers = requirements.inspect(line, offer)
            if blockers:
                search.rejected.update(blockers)
            else:
                matches.append(offer)
        result[line["line"]] = matches
    return result


def summarize(plan, inventory, shipping_cents):
    material_total = sum(line["subtotal_cents"] for line in plan)
    approach = []
    for line in sorted(plan, key=lambda item: item["line"]):
        packs = []
        for offer_id, count in line["takes"]:
            offer = inventory[offer_id]
            packs.append({"offer": offer_id, "packs": count, "supplier": offer["supplier"],
                          "revision": offer["revision"], "spec": offer["spec"],
                          "pack_size": offer["pack_size"], "pack_cents": offer["pack_cents"]})
        result = {name: line[name] for name in ("line", "quantity", "extra", "subtotal_cents", "preference_penalty")}
        approach.append({**result, "packs": packs})
    return {"lines": approach, "shipping_cents": shipping_cents, "material_cents": material_total,
            "total_cents": material_total + shipping_cents,
            "preference_penalty": sum(item["preference_penalty"] for item in plan),
            "extra_units": sum(item["extra"] for item in plan)}


def picks(package):
    return tuple((line["line"], tuple((pack["offer"], pack["packs"]) for pack in line["packs"]))
                 for line in package["lines"])


def sort_key(package):
    return (package["preference_penalty"], package["total_cents"], package["extra_units"], picks(package))


def cost_key(package):
    return (package["total_cents"], package["extra_units"], package["preference_penalty"], picks(package))


def packages(profile, inventory, limit, key=sort_key):
    search = Search()
    matches = eligible(profile, inventory, search)
    available = {code: offer["available"] for code, offer in inventory.items()}
    quote = {row["supplier"]: row["shipping_cents"] for row in inventory.values()}
    budget = profile["budget_cents"]
    choices = [(line["line"], line_options(line, matches[line["line"]], budget, search))
               for line in profile["lines"]]
    uncovered = [name for name, candidates in choices if not candidates]
    if uncovered:
        return [], {"searched": search.visited, "uncovered": uncovered, "pruned": dict(search.rejected)}
    choices.sort(key=lambda item: (len(item[1]), item[0]))

    def product(index, pending, remaining, suppliers, materials, shipping):
        search.tick()
        if index == len(choices):
            yield summarize(pending, inventory, shipping)
            return
        for option in choices[index][1]:
            search.tick()
            new_suppliers = {inventory[offer]["supplier"] for offer, _ in option["takes"]} - suppliers
            costs = materials + option["subtotal_cents"]
            fees = shipping + sum(quote[supplier] for supplier in new_suppliers)
            blocked = [offer for offer, count in option["takes"] if remaining[offer] < count]
            if blocked:
                search.rejected["shared-stock"] += 1
                continue
            if len(suppliers) + len(new_suppliers) > profile["supplier_cap"]:
                search.rejected["supplier-cap"] += 1
                continue
            if costs + fees > budget:
                search.rejected["budget"] += 1
                continue
            for offer, count in option["takes"]:
                remaining[offer] -= count
            yield from product(index + 1, pending + [option], remaining, suppliers | new_suppliers, costs, fees)
            for offer, count in option["takes"]:
                remaining[offer] += count

    best = nsmallest(limit, product(0, [], available, set(), 0, 0), key=key)
    return best, {"searched": search.visited, "uncovered": uncovered, "pruned": dict(search.rejected)}
