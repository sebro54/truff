"""
Audit des images produit Truffeo (lecture seule, n'ecrit rien dans Shopify).

Pour chaque fiche active :
  - nombre d'images, nombre d'images HD (plus petit cote >= HD_MIN px)
  - images de faible qualite (plus petit cote < LOW_MAX px)
  - images disponibles dans le flux Hofman pour la meme reference / EAN

Sorties (dossier rapports/) :
  - audit_images.csv           une ligne par fiche
  - audit_images_resume.txt    totaux par marque et structure du flux Hofman
"""

import os
import csv
import sys
import json
import time
import collections
import requests

SHOPIFY_TOKEN = os.environ.get("SHOPIFY_TOKEN", "")
SHOPIFY_STORE = os.environ.get("SHOPIFY_STORE", "")
HOFMAN_API_KEY = os.environ.get("HOFMAN_API_KEY", "")
HOFMAN_LOCALE = os.environ.get("HOFMAN_LOCALE", "nl")
HOFMAN_BASE = "https://api-prod.hofmananimalcare.nl"
GRAPHQL_URL = f"https://{SHOPIFY_STORE}/admin/api/2026-01/graphql.json"

HD_MIN = int(os.environ.get("HD_MIN", "1000"))
LOW_MAX = int(os.environ.get("LOW_MAX", "800"))
TARGET = int(os.environ.get("TARGET_IMAGES", "3"))
OUT_DIR = "rapports"

if not SHOPIFY_TOKEN or not SHOPIFY_STORE:
    sys.exit("SHOPIFY_TOKEN ou SHOPIFY_STORE manquant.")

HEADERS = {"X-Shopify-Access-Token": SHOPIFY_TOKEN,
           "Content-Type": "application/json"}

QUERY = """
query($after: String) {
  products(first: 25, after: $after, query: "status:active") {
    pageInfo { hasNextPage endCursor }
    nodes {
      id handle title vendor tags
      variants(first: 20) { nodes { sku barcode } }
      media(first: 20) {
        nodes { ... on MediaImage { image { url width height } } }
      }
    }
  }
}
"""


def gql(query, variables, tries=6):
    for i in range(tries):
        r = requests.post(GRAPHQL_URL, headers=HEADERS,
                          json={"query": query, "variables": variables},
                          timeout=90)
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(2 ** i)
            continue
        r.raise_for_status()
        data = r.json()
        errs = data.get("errors")
        if errs:
            if any("THROTTLED" in json.dumps(e) for e in errs):
                time.sleep(2 ** i)
                continue
            raise RuntimeError(json.dumps(errs)[:500])
        cost = data.get("extensions", {}).get("cost", {})
        avail = cost.get("throttleStatus", {}).get("currentlyAvailable", 1000)
        if avail < 300:
            time.sleep(3)
        return data["data"]
    raise RuntimeError("GraphQL : throttling persistant")


def shopify_products():
    after, out = None, []
    while True:
        d = gql(QUERY, {"after": after})["products"]
        out += d["nodes"]
        if not d["pageInfo"]["hasNextPage"]:
            return out
        after = d["pageInfo"]["endCursor"]


# ── Hofman ───────────────────────────────────────────────────────────────────

IMG_HINTS = ("image", "img", "photo", "picture", "foto", "media", "afbeelding")


def find_image_urls(obj, path=""):
    """Toutes les URL d'image d'un article, quel que soit le nom du champ."""
    found = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            found += find_image_urls(v, f"{path}.{k}" if path else k)
    elif isinstance(obj, list):
        for v in obj:
            found += find_image_urls(v, path)
    elif isinstance(obj, str):
        low = obj.lower()
        if low.startswith("http") and (
                any(h in path.lower() for h in IMG_HINTS)
                or low.split("?")[0].endswith((".jpg", ".jpeg", ".png", ".webp"))):
            found.append((path, obj))
    return found


def hofman_feed():
    if not HOFMAN_API_KEY:
        return []
    items, page = [], 1
    while True:
        r = requests.get(f"{HOFMAN_BASE}/feeds/variants/json",
                         headers={"Locale": HOFMAN_LOCALE,
                                  "Content-Type": "application/json"},
                         params={"api_key": HOFMAN_API_KEY,
                                 "page": page, "per_page": 100},
                         timeout=90)
        r.raise_for_status()
        data = r.json()
        batch = data if isinstance(data, list) else data.get(
            "data", data.get("items", []))
        if not batch:
            break
        items += batch
        if len(batch) < 100:
            break
        page += 1
    return items


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    resume = []

    hof = hofman_feed()
    hof_by_key = {}
    field_counter = collections.Counter()
    for it in hof:
        urls = find_image_urls(it)
        for p, _ in urls:
            field_counter[p] += 1
        uniq = list(dict.fromkeys(u for _, u in urls))
        for key in (it.get("ean"), it.get("article_number")):
            key = str(key or "").strip()
            if key and uniq:
                hof_by_key.setdefault(key, [])
                for u in uniq:
                    if u not in hof_by_key[key]:
                        hof_by_key[key].append(u)

    resume.append(f"Flux Hofman : {len(hof)} references")
    if hof:
        resume.append("Champs de l'article Hofman : "
                      + ", ".join(sorted(hof[0].keys())))
        resume.append("Champs contenant des URL d'image (nb d'occurrences) :")
        for p, n in field_counter.most_common(20):
            resume.append(f"  {p} : {n}")
        sample = next((it for it in hof if find_image_urls(it)), hof[0])
        resume.append("Exemple d'article (tronque) :")
        resume.append(json.dumps(sample, ensure_ascii=False)[:1500])

    prods = shopify_products()
    rows = []
    stats = collections.defaultdict(collections.Counter)
    for p in prods:
        imgs = [m["image"] for m in p["media"]["nodes"] if m and m.get("image")]
        sides = [min(i["width"] or 0, i["height"] or 0) for i in imgs]
        n = len(imgs)
        hd = sum(1 for s in sides if s >= HD_MIN)
        low = sum(1 for s in sides if s < LOW_MAX)
        keys = set()
        for v in p["variants"]["nodes"]:
            for k in (v.get("sku"), v.get("barcode")):
                if k:
                    keys.add(str(k).strip())
        hof_urls = []
        for k in keys:
            for u in hof_by_key.get(k, []):
                if u not in hof_urls:
                    hof_urls.append(u)
        if n == 0:
            etat = "aucune-image"
        elif hd >= TARGET:
            etat = "ok"
        elif n < TARGET:
            etat = "pas-assez"
        else:
            etat = "pas-assez-hd"
        vendor = p["vendor"] or "(vide)"
        stats[vendor][etat] += 1
        stats["TOTAL"][etat] += 1
        rows.append({
            "id": p["id"].split("/")[-1],
            "handle": p["handle"],
            "titre": p["title"],
            "marque": vendor,
            "etat": etat,
            "nb_images": n,
            "nb_hd": hd,
            "nb_faibles": low,
            "plus_petite": min(sides) if sides else "",
            "plus_grande": max(sides) if sides else "",
            "skus": " ".join(sorted(keys)),
            "nb_images_hofman": len(hof_urls),
            "images_hofman": " ".join(hof_urls),
        })

    with open(f"{OUT_DIR}/audit_images.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    etats = ["ok", "pas-assez-hd", "pas-assez", "aucune-image"]
    resume.append("")
    resume.append(f"Fiches actives : {len(rows)}  (HD = plus petit cote >= {HD_MIN} px,"
                  f" objectif {TARGET} images HD)")
    resume.append("marque;" + ";".join(etats) + ";total")
    order = sorted((v for v in stats if v != "TOTAL"),
                   key=lambda v: -sum(stats[v].values()))
    for v in ["TOTAL"] + order:
        c = stats[v]
        resume.append(f"{v};" + ";".join(str(c[e]) for e in etats)
                      + f";{sum(c.values())}")
    a_traiter = [r for r in rows if r["etat"] != "ok"]
    avec_hof = [r for r in a_traiter if r["nb_images_hofman"]]
    resume.append("")
    resume.append(f"A traiter : {len(a_traiter)}, dont {len(avec_hof)} avec des images"
                  " dans le flux Hofman")

    with open(f"{OUT_DIR}/audit_images_resume.txt", "w", encoding="utf-8") as f:
        f.write("\n".join(resume) + "\n")
    print("\n".join(resume))


if __name__ == "__main__":
    main()
