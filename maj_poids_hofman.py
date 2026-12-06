"""
Trufféo — Poids, dimensions et prix d'achat des produits Hofman.

Lit le flux Hofman (même API que la synchro de stock) et, pour chaque variante
Shopify appariée (EAN ou référence, même logique que truffeo_sync.py) :
  - écrit le poids d'expédition (inventoryItem.measurement.weight) ;
  - écrit le prix d'achat HT (inventoryItem.cost) ;
  - écrit les dimensions en métachamps de variante custom.longueur_cm /
    custom.largeur_cm / custom.hauteur_cm.

Les noms des champs du flux ne sont pas documentés dans ce dépôt : le script
les détecte (poids, longueur, largeur, hauteur) et déduit l'unité à partir des
valeurs. Un rapport (champs détectés, unités, compteurs, échantillon) est
enregistré dans le métachamp boutique truffeo.rapport_poids_hofman, pour
vérification depuis l'admin Shopify. Aucun prix ni donnée sensible n'est
écrit dans les journaux (dépôt public).

DRY_RUN=true : calcule et écrit seulement le rapport, sans toucher aux produits.
"""
import json
import os
import statistics
from datetime import datetime

import truffeo_sync as core

DRY_RUN = os.environ.get("DRY_RUN", "false").lower() == "true"
log = core.log


# ── Détection des champs du flux ─────────────────────────────────────────────

def num(value):
    if value is None:
        return None
    try:
        x = float(str(value).replace(",", ".").strip())
    except ValueError:
        return None
    return x if x > 0 else None


def all_keys(items, limit=300):
    keys = set()
    for it in items[:limit]:
        if isinstance(it, dict):
            keys.update(it.keys())
    return sorted(keys)


def pick_key(keys, items, include, exclude=(), prefer=()):
    """Choisit le champ le plus pertinent et le mieux rempli."""
    cands = [k for k in keys
             if any(w in k.lower() for w in include)
             and not any(w in k.lower() for w in exclude)]
    if not cands:
        return None

    def score(k):
        filled = sum(1 for it in items if num(it.get(k)) is not None)
        bonus = 10 ** 6 if any(p in k.lower() for p in prefer) else 0
        return bonus + filled

    best = max(cands, key=score)
    return best if score(best) % 10 ** 6 > 0 else None


def median_of(items, key):
    vals = [num(it.get(key)) for it in items]
    vals = [v for v in vals if v is not None]
    return statistics.median(vals) if vals else None


def weight_factor_to_kg(key, med):
    k = key.lower()
    if "gram" in k or k.endswith("_g") or "(g)" in k:
        return 0.001, "g"
    if k.endswith("_kg") or "(kg)" in k or "kilo" in k:
        return 1.0, "kg"
    # Sans indication : le poids médian d'un article animalerie se compte en
    # kilos (quelques unités) ou en grammes (plusieurs centaines).
    if med is not None and med > 50:
        return 0.001, "g (déduit)"
    return 1.0, "kg (déduit)"


def dim_factor_to_cm(key, med):
    k = key.lower()
    if "mm" in k:
        return 0.1, "mm"
    if k.endswith("_m") or "(m)" in k or "meter" in k or "metre" in k:
        return 100.0, "m"
    if "cm" in k:
        return 1.0, "cm"
    if med is not None and med > 400:
        return 0.1, "mm (déduit)"
    if med is not None and med < 3:
        return 100.0, "m (déduit)"
    return 1.0, "cm (déduit)"


def detect_fields(items):
    keys = all_keys(items)
    pack = ("package", "packaging", "verpakking", "shipping", "gross", "bruto", "colli")
    fields = {
        "poids": pick_key(keys, items, ("weight", "gewicht"),
                          prefer=pack),
        "longueur": pick_key(keys, items, ("length", "lengte", "depth", "diepte"),
                             exclude=("weight",), prefer=pack),
        "largeur": pick_key(keys, items, ("width", "breedte"),
                            exclude=("weight",), prefer=pack),
        "hauteur": pick_key(keys, items, ("height", "hoogte"),
                            exclude=("weight",), prefer=pack),
    }
    units = {}
    if fields["poids"]:
        units["poids"] = weight_factor_to_kg(fields["poids"],
                                             median_of(items, fields["poids"]))
    # Une seule unité pour les trois dimensions : médiane sur l'ensemble.
    dim_vals = [num(it.get(fields[n])) for n in ("longueur", "largeur", "hauteur")
                if fields[n] for it in items]
    dim_vals = [v for v in dim_vals if v is not None]
    dim_med = statistics.median(dim_vals) if dim_vals else None
    for name in ("longueur", "largeur", "hauteur"):
        if fields[name]:
            units[name] = dim_factor_to_cm(fields[name], dim_med)
    return keys, fields, units


# ── Shopify ──────────────────────────────────────────────────────────────────

VARIANTS_QUERY = """
query($cursor: String) {
  productVariants(first: 100, after: $cursor) {
    pageInfo { hasNextPage endCursor }
    nodes {
      id sku barcode
      product { title }
      inventoryItem { id }
    }
  }
}
"""


def get_variants():
    out, cursor = [], None
    while True:
        data = core.gql(VARIANTS_QUERY, {"cursor": cursor})
        block = data["productVariants"]
        out += block["nodes"]
        if not block["pageInfo"]["hasNextPage"]:
            return out
        cursor = block["pageInfo"]["endCursor"]


def update_items(updates):
    """updates : liste de (inventoryItemId, input). Par lots de 20 alias."""
    errors = 0
    for i in range(0, len(updates), 20):
        chunk = updates[i:i + 20]
        parts, variables, decls = [], {}, []
        for j, (iid, inp) in enumerate(chunk):
            decls.append(f"$id{j}: ID!, $in{j}: InventoryItemInput!")
            parts.append(f"u{j}: inventoryItemUpdate(id: $id{j}, input: $in{j}) "
                         f"{{ userErrors {{ field message }} }}")
            variables[f"id{j}"] = iid
            variables[f"in{j}"] = inp
        query = f"mutation({', '.join(decls)}) {{ {' '.join(parts)} }}"
        data = core.gql(query, variables)
        for j in range(len(chunk)):
            errs = data[f"u{j}"]["userErrors"]
            if errs:
                errors += 1
                log.warning(f"    inventoryItemUpdate : {errs[0]['message']}")
    return errors


def set_metafields(metafields):
    errors = 0
    for i in range(0, len(metafields), 25):
        data = core.gql("""
        mutation($m: [MetafieldsSetInput!]!) {
          metafieldsSet(metafields: $m) { userErrors { field message } }
        }""", {"m": metafields[i:i + 25]})
        errs = data["metafieldsSet"]["userErrors"]
        if errs:
            errors += len(errs)
            log.warning(f"    metafieldsSet : {errs[0]['message']}")
    return errors


def save_report(report):
    shop_id = core.gql("{ shop { id } }")["shop"]["id"]
    data = core.gql("""
    mutation($m: [MetafieldsSetInput!]!) {
      metafieldsSet(metafields: $m) { userErrors { field message } }
    }""", {"m": [{
        "ownerId": shop_id, "namespace": "truffeo", "key": "rapport_poids_hofman",
        "type": "json", "value": json.dumps(report, ensure_ascii=False),
    }]})
    errs = data["metafieldsSet"]["userErrors"]
    if errs:
        log.warning(f"  Rapport non enregistré : {errs[0]['message']}")
    else:
        log.info("  Rapport enregistré dans le métachamp truffeo.rapport_poids_hofman")


# ── Programme principal ──────────────────────────────────────────────────────

def main():
    log.info("=== Poids, dimensions et prix d'achat Hofman ===")
    items = core.get_hofman_variants()
    keys, fields, units = detect_fields(items)
    # Dans le flux Hofman, poids (kg) et dimensions (cm) sont dans "package" :
    # consumer_net_weight, consumer_size_length / _width / _height.
    log.info(f"  Champs du flux : {', '.join(keys)}")
    for name, key in fields.items():
        log.info(f"  {name} -> {key or 'introuvable'} "
                 f"({units[name][1] if name in units else '-'})")

    by_ean, by_ref = {}, {}
    for it in items:
        ref = str(it.get("article_number") or "").strip()
        ean = str(it.get("ean") or "").strip()
        if ref:
            by_ref[ref] = it
        if ean:
            by_ean[ean] = it

    variants = get_variants()
    item_updates, metafields, sample = [], [], []
    n_match = n_weight = n_cost = n_dims = 0

    for v in variants:
        sku = (v.get("sku") or "").strip()
        bar = (v.get("barcode") or "").strip()
        it = (by_ean.get(bar) if bar else None) \
            or (by_ref.get(sku) if sku else None) \
            or (by_ean.get(sku) if sku else None)
        if not it:
            continue
        n_match += 1

        inp, dims = {}, {}
        pkg = it.get("package") if isinstance(it.get("package"), dict) else {}
        w = num(pkg.get("consumer_net_weight"))
        if w is None and fields["poids"]:
            w = num(it.get(fields["poids"]))
        if w is not None:
            inp["measurement"] = {"weight": {"value": round(w, 3), "unit": "KILOGRAMS"}}
            n_weight += 1
        cost = num(it.get("your_price_ex_vat"))
        if cost is not None:
            inp["cost"] = f"{cost:.2f}"
            n_cost += 1
        for name, key in (("longueur", "consumer_size_length"),
                          ("largeur", "consumer_size_width"),
                          ("hauteur", "consumer_size_height")):
            d = num(pkg.get(key))
            if d is not None:
                dims[name] = round(d, 1)
        if dims:
            n_dims += 1
            for name, cm in dims.items():
                metafields.append({
                    "ownerId": v["id"], "namespace": "custom",
                    "key": f"{name}_cm", "type": "number_decimal",
                    "value": str(cm),
                })
        if inp:
            item_updates.append((v["inventoryItem"]["id"], inp))
        if len(sample) < 8 and (dims or "measurement" in inp):
            sample.append({
                "produit": v["product"]["title"][:60], "sku": sku,
                "poids_kg": inp.get("measurement", {}).get("weight", {}).get("value"),
                "dimensions_cm": dims,
            })

    log.info(f"  {n_match} variantes appariées — poids : {n_weight}, "
             f"prix d'achat : {n_cost}, dimensions : {n_dims}")

    err_items = err_meta = 0
    if DRY_RUN:
        log.info("  DRY_RUN actif : aucune écriture sur les produits.")
    else:
        err_items = update_items(item_updates)
        err_meta = set_metafields(metafields)
        log.info(f"  Écritures terminées — erreurs : {err_items} articles, "
                 f"{err_meta} métachamps")

    save_report({
        "date": datetime.now().astimezone().isoformat(timespec="seconds"),
        "simulation": DRY_RUN,
        "champs_flux": keys,
        "champs_retenus": fields,
        "unites": {k: u[1] for k, u in units.items()},
        "variantes_appariees": n_match,
        "poids_ecrits": n_weight,
        "prix_achat_ecrits": n_cost,
        "dimensions_ecrites": n_dims,
        "erreurs": {"articles": err_items, "metachamps": err_meta},
        "echantillon": sample,
        "structure": {
            k: [it.get(k) for it in items if it.get(k)][:3]
            for k in ("package", "volumes", "order_multiple", "min_order_amount")
        },
    })


if __name__ == "__main__":
    main()
