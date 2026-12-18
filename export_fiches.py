"""Export en lecture seule des textes et images Hofman pour une liste de references.

N'ecrit rien dans Shopify. Aucun prix ni stock n'est exporte (depot public).
References : config/export_fiches_refs.txt. Resultat : rapports/export_fiches.json
"""
import json
import os
import time

import requests

KEY = os.environ["HOFMAN_API_KEY"]
URL = "https://api-prod.hofmananimalcare.nl/feeds/variants/json"
REFS = set(open("config/export_fiches_refs.txt", encoding="utf-8").read().split())
EXCLUS = ("price", "prijs", "vat", "stock", "voorraad", "discount", "margin")


def nettoie(v):
    if isinstance(v, dict):
        return {k: nettoie(x) for k, x in v.items()
                if not any(m in k.lower() for m in EXCLUS)}
    if isinstance(v, list):
        return [nettoie(x) for x in v]
    return v


def flux(locale):
    page = 1
    while True:
        for essai in range(4):
            try:
                r = requests.get(URL, headers={"Locale": locale},
                                 params={"api_key": KEY, "page": page, "per_page": 100},
                                 timeout=90)
                if r.status_code == 200:
                    break
            except requests.RequestException:
                pass
            time.sleep(3 * (essai + 1))
        else:
            raise SystemExit(f"Flux Hofman illisible ({locale}, page {page})")
        d = r.json()
        lot = d if isinstance(d, list) else d.get("data", d.get("items", []))
        yield from lot
        if len(lot) < 100:
            return
        page += 1


out = {}
for loc in ("en", "nl"):
    n = 0
    for it in flux(loc):
        ref = str(it.get("article_number") or "").strip()
        if ref in REFS:
            out.setdefault(ref, {})[loc] = nettoie(it)
            n += 1
    print(loc, n)
os.makedirs("rapports", exist_ok=True)
texte = json.dumps(out, ensure_ascii=False, indent=1)
if KEY in texte:
    raise SystemExit("Cle API presente dans l'export : abandon")
open("rapports/export_fiches.json", "w", encoding="utf-8").write(texte)
