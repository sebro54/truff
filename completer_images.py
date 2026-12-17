"""
Complete les images des fiches Truffeo a partir du flux Hofman.

Regles :
  - fiches actives qui n'ont pas encore TARGET images HD ;
  - images Hofman de la meme reference (SKU) ou du meme EAN uniquement ;
  - on ignore les visuels generiques partages par plus de MAX_SHARED fiches
    (bannieres de marque, logos) ;
  - on ignore une image deja presente sur la fiche (comparaison visuelle dHash) ;
  - on n'ajoute que des images dont le plus petit cote fait au moins MIN_SIDE px ;
  - au plus MAX_TOTAL images par fiche ;
  - AJOUT SEULEMENT : aucune image existante n'est supprimee. Les images
    existantes qui ont un equivalent Hofman en meilleure definition sont
    seulement listees dans le rapport (colonne remplacables).

DRY_RUN=true (defaut) : n'ecrit rien, produit le rapport de ce qui serait fait.
"""

import io
import os
import re
from urllib.parse import unquote
import csv
import sys
import json
import time
import collections
import requests
from PIL import Image

SHOPIFY_TOKEN = os.environ.get("SHOPIFY_TOKEN", "")
SHOPIFY_STORE = os.environ.get("SHOPIFY_STORE", "")
HOFMAN_API_KEY = os.environ.get("HOFMAN_API_KEY", "")
HOFMAN_LOCALE = os.environ.get("HOFMAN_LOCALE", "nl")
HOFMAN_BASE = "https://api-prod.hofmananimalcare.nl"
GRAPHQL_URL = f"https://{SHOPIFY_STORE}/admin/api/2026-01/graphql.json"

DRY_RUN = os.environ.get("DRY_RUN", "true").lower() in ("1", "true", "yes")
HD_MIN = int(os.environ.get("HD_MIN", "1000"))
MIN_SIDE = int(os.environ.get("MIN_SIDE", "800"))
TARGET = int(os.environ.get("TARGET_IMAGES", "3"))
MAX_TOTAL = int(os.environ.get("MAX_TOTAL", "8"))
MAX_SHARED = int(os.environ.get("MAX_SHARED", "3"))
LIMIT = int(os.environ.get("LIMIT") or 0)  # 0 = pas de limite
OUT_DIR = "rapports"

if not SHOPIFY_TOKEN or not SHOPIFY_STORE or not HOFMAN_API_KEY:
    sys.exit("SHOPIFY_TOKEN, SHOPIFY_STORE ou HOFMAN_API_KEY manquant.")

HEADERS = {"X-Shopify-Access-Token": SHOPIFY_TOKEN,
           "Content-Type": "application/json"}
SESSION = requests.Session()

QUERY = """
query($after: String) {
  products(first: 25, after: $after, query: "status:active") {
    pageInfo { hasNextPage endCursor }
    nodes {
      id title
      variants(first: 20) { nodes { sku barcode } }
      media(first: 20) {
        nodes { ... on MediaImage { id image { url width height } } }
      }
    }
  }
}
"""

MUTATION = """
mutation($id: ID!, $media: [CreateMediaInput!]) {
  productUpdate(product: {id: $id}, media: $media) {
    product { id mediaCount { count } }
    userErrors { field message }
  }
}
"""


def gql(query, variables, tries=6):
    for i in range(tries):
        r = SESSION.post(GRAPHQL_URL, headers=HEADERS,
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
        avail = (data.get("extensions", {}).get("cost", {})
                 .get("throttleStatus", {}).get("currentlyAvailable", 1000))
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


def hofman_feed():
    items, page = [], 1
    while True:
        r = SESSION.get(f"{HOFMAN_BASE}/feeds/variants/json",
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


def image_urls(it):
    imgs = it.get("images") or []
    out = []
    for x in imgs:
        u = x if isinstance(x, str) else (
            x.get("url") or x.get("original") or x.get("src") if isinstance(x, dict) else None)
        if isinstance(u, str) and u.startswith("http"):
            out.append(u)
    return out


_cache = {}


def fetch_info(url):
    """(largeur, hauteur, dhash) d'une image, ou None si illisible."""
    if url in _cache:
        return _cache[url]
    info = None
    for i in range(3):
        try:
            r = SESSION.get(url, timeout=60)
            if r.status_code == 200:
                im = Image.open(io.BytesIO(r.content))
                w, h = im.size
                # Transparence aplatie sur blanc : un PNG detoure et sa copie
                # Shopify doivent donner la meme empreinte.
                im = im.convert("RGBA")
                bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
                bg.alpha_composite(im)
                g = bg.convert("L").resize((9, 8), Image.LANCZOS)
                px = list(g.getdata())
                bits = 0
                for row in range(8):
                    for col in range(8):
                        bits = (bits << 1) | (px[row * 9 + col] > px[row * 9 + col + 1])
                info = (w, h, bits)
            break
        except Exception:
            time.sleep(2)
    _cache[url] = info
    return info


def shopify_thumb(url):
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}width=256"


def close(a, b, tol=10):
    return bin(a ^ b).count("1") <= tol


_UUID = re.compile(r"_[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def stem(url):
    """Nom de fichier normalise, comme Shopify le reecrit a l'import :
    'ADDI014+2.png' et '.../ADDI014_2_7d3d6f1b-....png' donnent 'addi014_2'."""
    name = unquote(url.split("?")[0].rsplit("/", 1)[-1])
    name = name.rsplit(".", 1)[0].lower()
    name = _UUID.sub("", name)
    return re.sub(r"[^a-z0-9]+", "_", name).strip("_")


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    hof = hofman_feed()
    by_key = collections.defaultdict(list)
    for it in hof:
        urls = image_urls(it)
        for key in (it.get("ean"), it.get("article_number")):
            key = str(key or "").strip()
            if key:
                for u in urls:
                    if u not in by_key[key]:
                        by_key[key].append(u)

    prods = shopify_products()

    # Images Hofman candidates par fiche, et frequence de chaque URL
    cand = {}
    freq = collections.Counter()
    for p in prods:
        keys = set()
        for v in p["variants"]["nodes"]:
            for k in (v.get("sku"), v.get("barcode")):
                if k:
                    keys.add(str(k).strip())
        urls = []
        for k in sorted(keys):
            for u in by_key.get(k, []):
                if u not in urls:
                    urls.append(u)
        if urls:
            cand[p["id"]] = urls
            for u in urls:
                freq[u] += 1

    rows = []
    done = 0
    for p in prods:
        urls = cand.get(p["id"])
        if not urls:
            continue
        imgs = [m for m in p["media"]["nodes"] if m and m.get("image")]
        hd_now = sum(1 for m in imgs
                     if min(m["image"]["width"] or 0, m["image"]["height"] or 0) >= HD_MIN)
        if hd_now >= TARGET:
            continue
        if LIMIT and done >= LIMIT:
            break

        existing = []
        for m in imgs:
            inf = fetch_info(shopify_thumb(m["image"]["url"]))
            if inf:
                existing.append((m, inf[2]))

        to_add, skipped, replaceable = [], collections.Counter(), []
        seen_hashes = [h for _, h in existing]
        existing_stems = {stem(m["image"]["url"]) for m in imgs}
        for u in urls:
            if freq[u] > MAX_SHARED:
                skipped["generique"] += 1
                continue
            if stem(u) in existing_stems:
                skipped["deja-presente"] += 1
                continue
            inf = fetch_info(u)
            if not inf:
                skipped["illisible"] += 1
                continue
            w, h, hh = inf
            side = min(w, h)
            dup = [m for m, eh in existing if close(eh, hh)]
            if dup:
                for m in dup:
                    old = min(m["image"]["width"] or 0, m["image"]["height"] or 0)
                    if side >= HD_MIN and old < HD_MIN:
                        replaceable.append(m["id"].split("/")[-1])
                skipped["deja-presente"] += 1
                continue
            if any(close(s, hh) for s in seen_hashes):
                skipped["doublon-hofman"] += 1
                continue
            if side < MIN_SIDE:
                skipped["trop-petite"] += 1
                continue
            if len(imgs) + len(to_add) >= MAX_TOTAL:
                skipped["plafond"] += 1
                continue
            to_add.append((u, side))
            seen_hashes.append(hh)

        # HD d'abord
        to_add.sort(key=lambda x: -x[1])
        statut = "rien-a-ajouter"
        if to_add:
            statut = "simulation" if DRY_RUN else "ajoute"
            if not DRY_RUN:
                media = [{"originalSource": u, "mediaContentType": "IMAGE",
                          "alt": p["title"]} for u, _ in to_add]
                res = gql(MUTATION, {"id": p["id"], "media": media})["productUpdate"]
                if res["userErrors"]:
                    statut = "erreur: " + "; ".join(e["message"] for e in res["userErrors"])
            done += 1

        hd_after = hd_now + sum(1 for _, s in to_add if s >= HD_MIN)
        rows.append({
            "id": p["id"].split("/")[-1],
            "titre": p["title"],
            "statut": statut,
            "images_avant": len(imgs),
            "hd_avant": hd_now,
            "ajoutees": len(to_add),
            "images_apres": len(imgs) + len(to_add),
            "hd_apres": hd_after,
            "objectif_atteint": "oui" if hd_after >= TARGET else "non",
            "ignorees": " ".join(f"{k}={v}" for k, v in skipped.items()),
            "remplacables": " ".join(dict.fromkeys(replaceable)),
            "urls_ajoutees": " ".join(u for u, _ in to_add),
        })

    name = "completer_images_simulation.csv" if DRY_RUN else "completer_images.csv"
    with open(f"{OUT_DIR}/{name}", "w", newline="", encoding="utf-8") as f:
        if rows:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)

    c = collections.Counter(r["statut"].split(":")[0] for r in rows)
    resume = [
        f"Mode : {'SIMULATION' if DRY_RUN else 'ECRITURE'}",
        f"Fiches avec images Hofman et sous l'objectif : {len(rows)}",
        f"Statuts : {dict(c)}",
        f"Images ajoutees : {sum(r['ajoutees'] for r in rows)}",
        f"Fiches qui atteignent {TARGET} images HD apres ajout : "
        f"{sum(1 for r in rows if r['objectif_atteint'] == 'oui')}",
        f"Fiches avec images existantes remplacables par une version HD : "
        f"{sum(1 for r in rows if r['remplacables'])}",
    ]
    with open(f"{OUT_DIR}/{name.replace('.csv', '_resume.txt')}", "w",
              encoding="utf-8") as f:
        f.write("\n".join(resume) + "\n")
    print("\n".join(resume))


if __name__ == "__main__":
    main()
