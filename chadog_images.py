"""
Images HD Chadog pour les fiches Truffeo (lecture seule : n'ecrit rien dans Shopify).

Entree : fichier texte, une fiche par ligne :
    id_produit|SKU1 SKU2...|media_id=nom_fichier_cdn,media_id=...
Pour chaque fiche :
  1. recherche de la reference sur chadog.fr et ouverture de la page produit ;
  2. controle : la page doit citer une des references de la fiche ;
  3. releve des images de la galerie (data-image-large-src), en version
     marketplace_default (1200 px) ;
  4. comparaison visuelle (dHash) avec les images deja sur la fiche :
       - meme image en meilleure definition -> "remplace" (media existant -> URL HD)
       - image absente de la fiche          -> "nouvelle"
Sortie : JSON du plan + planche contact JPEG par fiche pour verification.

Usage : python chadog_images.py fiches.txt sortie_dir
"""
import io
import os
import re
import sys
import json
import time
import html
import urllib.parse
import requests
from PIL import Image, ImageDraw

BASE = "https://www.chadog.fr"
CDN = "https://cdn.shopify.com/s/files/1/0964/4579/2633/files/"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36",
      "Accept-Language": "fr-FR,fr;q=0.9"}
S = requests.Session()
S.headers.update(UA)


def get(url, binary=False):
    for i in range(3):
        try:
            r = S.get(url, timeout=40)
            if r.status_code == 200:
                return r.content if binary else r.text
            if r.status_code == 404:
                return None
        except requests.RequestException:
            pass
        time.sleep(1.5 * (i + 1))
    return None


def load(data):
    im = Image.open(io.BytesIO(data))
    im.load()
    im = im.convert("RGBA")
    bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
    bg.alpha_composite(im)
    return bg.convert("RGB")


def dhash(im):
    g = im.convert("L").resize((17, 16), Image.LANCZOS)
    px = list(g.getdata())
    bits = 0
    for r in range(16):
        for c in range(16):
            bits = (bits << 1) | (px[r * 17 + c] > px[r * 17 + c + 1])
    return bits


def dist(a, b):
    return bin(a ^ b).count("1")


def search(term):
    q = urllib.parse.quote(term)
    page = get(f"{BASE}/fr/recherche?controller=search&s={q}")
    if not page:
        return []
    links = re.findall(r'href="(https://www\.chadog\.fr/fr/p/[^"#]+\.html)', page)
    return list(dict.fromkeys(links))


def gallery(page):
    urls = re.findall(r'data-image-large-src="([^"]+)"', page)
    ids = []
    for u in urls:
        m = re.search(r"chadog\.fr/(\d+)-[a-z_]+/([^\"/]+\.jpg)", u)
        if m and (m.group(1), m.group(2)) not in ids:
            ids.append((m.group(1), m.group(2)))
    return [f"{BASE}/{i}-marketplace_default/{n}" for i, n in ids]


def main(src, out):
    os.makedirs(out, exist_ok=True)
    plan = []
    for line in open(src, encoding="utf-8"):
        line = line.strip()
        if not line:
            continue
        pid, skus, media = line.split("|")
        skus = skus.split()
        existing = []
        for m in media.split(","):
            mid, name = m.split("=", 1)
            existing.append({"id": mid, "url": CDN + name})
        entry = {"product_id": pid, "skus": skus, "page": None,
                 "statut": "", "remplace": [], "nouvelles": [], "existantes": len(existing)}
        page_url, page = None, None
        for term in (skus or []):
            for link in search(term)[:4]:
                p = get(link)
                if p and re.search(r"(?<![A-Z0-9])" + re.escape(term) + r"(?![0-9])", p):
                    page_url, page = link, p
                    break
            if page:
                break
        if not page:
            entry["statut"] = "page-introuvable" if skus else "sans-reference"
            plan.append(entry)
            print(pid, entry["statut"])
            continue
        entry["page"] = page_url
        hd = []
        for u in gallery(page):
            data = get(u, binary=True)
            if not data:
                continue
            im = load(data)
            hd.append({"url": u, "w": im.width, "h": im.height, "hash": dhash(im), "im": im})
        ex = []
        for e in existing:
            data = get(e["url"].split("?")[0] + "?width=400", binary=True)
            if data:
                im = load(data)
                ex.append({**e, "hash": dhash(im), "im": im})
        used = set()
        for e in ex:
            best = min(hd, key=lambda h: dist(h["hash"], e["hash"]), default=None)
            if best and dist(best["hash"], e["hash"]) <= 40 and best["url"] not in used:
                entry["remplace"].append({"media_id": e["id"], "hd": best["url"],
                                          "taille": [best["w"], best["h"]],
                                          "distance": dist(best["hash"], e["hash"])})
                used.add(best["url"])
        for h in hd:
            if h["url"] not in used:
                entry["nouvelles"].append({"url": h["url"], "taille": [h["w"], h["h"]]})
        entry["statut"] = "ok"
        # Planche contact : ligne 1 = existantes, ligne 2 = HD chadog
        th = 180
        cols = max(len(ex), len(hd), 1)
        sheet = Image.new("RGB", (cols * (th + 6), 2 * (th + 24)), "white")
        d = ImageDraw.Draw(sheet)
        for row, items in enumerate((ex, hd)):
            for i, it in enumerate(items):
                t = it["im"].copy()
                t.thumbnail((th, th))
                x, y = i * (th + 6), row * (th + 24)
                sheet.paste(t, (x, y))
                label = ("E " if row == 0 else "N ") + (
                    "remplace" if row == 1 and it["url"] in used else "")
                d.text((x + 2, y + th + 4), label, fill="black")
        sheet.save(f"{out}/{pid}.jpg", quality=80)
        plan.append(entry)
        print(pid, "ok", "remplace", len(entry["remplace"]), "nouvelles", len(entry["nouvelles"]))
    with open(f"{out}/plan.json", "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
