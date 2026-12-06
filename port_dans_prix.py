"""
Trufféo — Report d'une partie du transport dans le prix des produits Hofman.

Règle : un tarif de livraison est « abusif » quand il dépasse 50 % du prix de
la variante. On passe alors la variante au palier inférieur et on ajoute la
différence de tarif à son prix (et au prix barré s'il existe), arrondi au X,90.

  Palier 99 € -> 69 € : +30 €   (prix < 198 €)
  Palier 69 € -> 29 € : +40 €   (prix < 138 €)
  Palier 29 € -> Profil général (9,99 €, offert dès 89 €) : +20 €   (prix < 58 €)

Seulement les variantes de produits ACTIFS rattachées à l'emplacement Hofman.
Les produits d'autres fournisseurs (Chadog, etc.) ne sont jamais modifiés.

Exceptions (classement corrigé sans toucher au prix) :
  - piscines et kit de montage -> Profil général
  - fourches à copeaux -> palier 29 €

DRY_RUN=true : calcule seulement. Rapport dans le métachamp boutique
truffeo.rapport_port_dans_prix.
"""
import json
import math
import os
import re
from datetime import datetime

import truffeo_sync as core

DRY_RUN = os.environ.get("DRY_RUN", "true").lower() == "true"
log = core.log

P_GENERAL = "gid://shopify/DeliveryProfile/131480486265"
P29 = "gid://shopify/DeliveryProfile/142999912825"
P69 = "gid://shopify/DeliveryProfile/136843198841"
P99 = "gid://shopify/DeliveryProfile/142999683449"

# palier source -> (palier cible, supplément, seuil de prix)
RULES = {
    P99: (P69, 30, 198),
    P69: (P29, 40, 138),
    P29: (P_GENERAL, 20, 58),
}
EXCEPTIONS = [
    (re.compile(r"piscine|kit de montage", re.I), P_GENERAL),
    (re.compile(r"fourche", re.I), P29),
]

ITEMS_QUERY = """
query($id: ID!, $cursor: String) {
  deliveryProfile(id: $id) {
    profileItems(first: 10, after: $cursor) {
      pageInfo { hasNextPage endCursor }
      nodes {
        product { id title status }
        variants(first: 30) {
          nodes {
            id title price compareAtPrice
            inventoryItem { inventoryLevels(first: 3) { nodes { location { name } } } }
          }
        }
      }
    }
  }
}
"""


def round_x90(value):
    """Arrondit vers le haut au prix en X,90."""
    v = round(value, 2)
    if abs((v - 0.90) - round(v - 0.90)) < 0.005:
        return round(v, 2)
    return round(math.ceil(v - 0.90) + 0.90, 2)


def profile_items(pid):
    out, cursor = [], None
    while True:
        data = core.gql(ITEMS_QUERY, {"id": pid, "cursor": cursor})
        block = data["deliveryProfile"]["profileItems"]
        out += block["nodes"]
        if not block["pageInfo"]["hasNextPage"]:
            return out
        cursor = block["pageInfo"]["endCursor"]


def is_hofman(variant):
    levels = variant["inventoryItem"]["inventoryLevels"]["nodes"]
    return any(l["location"]["name"].strip().lower() == "hofman" for l in levels)


def plan():
    moves = {}          # palier cible -> [variant ids]
    prices = {}         # product id -> [variant inputs]
    report = []
    for src, (dst, extra, limit) in RULES.items():
        for node in profile_items(src):
            prod = node["product"]
            if prod["status"] != "ACTIVE":
                continue
            for v in node["variants"]["nodes"]:
                if not is_hofman(v):
                    continue
                price = float(v["price"])
                exc = next((target for rx, target in EXCEPTIONS
                            if rx.search(prod["title"])), None)
                if exc:
                    if exc != src:
                        moves.setdefault(exc, []).append(v["id"])
                        report.append({"produit": prod["title"][:70],
                                       "variante": v["title"][:40],
                                       "prix": price, "nouveau_prix": price,
                                       "palier": "exception"})
                    continue
                if price >= limit:
                    continue
                new_price = round_x90(price + extra)
                inp = {"id": v["id"], "price": f"{new_price:.2f}"}
                if v.get("compareAtPrice"):
                    cap = round_x90(float(v["compareAtPrice"]) + extra)
                    inp["compareAtPrice"] = f"{cap:.2f}"
                prices.setdefault(prod["id"], []).append(inp)
                moves.setdefault(dst, []).append(v["id"])
                report.append({"produit": prod["title"][:70],
                               "variante": v["title"][:40],
                               "prix": price, "nouveau_prix": new_price,
                               "supplement": extra})
    return moves, prices, report


def apply(moves, prices):
    errors = 0
    for pid, inputs in prices.items():
        data = core.gql("""
        mutation($p: ID!, $v: [ProductVariantsBulkInput!]!) {
          productVariantsBulkUpdate(productId: $p, variants: $v) {
            userErrors { field message }
          }
        }""", {"p": pid, "v": inputs})
        errs = data["productVariantsBulkUpdate"]["userErrors"]
        if errs:
            errors += 1
            log.warning(f"    prix : {errs[0]['message']}")
    for dst, vids in moves.items():
        for i in range(0, len(vids), 100):
            data = core.gql("""
            mutation($id: ID!, $p: DeliveryProfileInput!) {
              deliveryProfileUpdate(id: $id, profile: $p) {
                userErrors { field message }
              }
            }""", {"id": dst, "p": {"variantsToAssociate": vids[i:i + 100]}})
            errs = data["deliveryProfileUpdate"]["userErrors"]
            if errs:
                errors += 1
                log.warning(f"    palier : {errs[0]['message']}")
    return errors


def main():
    log.info("=== Report du transport dans le prix (Hofman) ===")
    moves, prices, report = plan()
    n_prices = sum(len(v) for v in prices.values())
    n_moves = sum(len(v) for v in moves.values())
    log.info(f"  {n_prices} prix a modifier, {n_moves} variantes a changer de palier")
    errors = 0
    if DRY_RUN:
        log.info("  DRY_RUN actif : aucune ecriture.")
    else:
        errors = apply(moves, prices)
        log.info(f"  Termine — erreurs : {errors}")

    shop_id = core.gql("{ shop { id } }")["shop"]["id"]
    core.gql("""
    mutation($m: [MetafieldsSetInput!]!) {
      metafieldsSet(metafields: $m) { userErrors { field message } }
    }""", {"m": [{
        "ownerId": shop_id, "namespace": "truffeo",
        "key": "rapport_port_dans_prix", "type": "json",
        "value": json.dumps({
            "date": datetime.now().astimezone().isoformat(timespec="seconds"),
            "simulation": DRY_RUN, "prix_modifies": n_prices,
            "changements_palier": n_moves, "erreurs": errors,
            "detail": report,
        }, ensure_ascii=False),
    }]})


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Journaux publics : l'erreur est rangee dans le metachamp boutique.
        import traceback
        shop_id = core.gql("{ shop { id } }")["shop"]["id"]
        core.gql("""
        mutation($m: [MetafieldsSetInput!]!) {
          metafieldsSet(metafields: $m) { userErrors { field message } }
        }""", {"m": [{"ownerId": shop_id, "namespace": "truffeo",
                      "key": "rapport_port_dans_prix", "type": "json",
                      "value": json.dumps({"erreur": repr(exc)[:500],
                                           "trace": traceback.format_exc()[-1500:]})}]})
        raise
