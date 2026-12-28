"""
Truffeo - Controle hebdomadaire de la boutique (LECTURE SEULE).

Cherche ce qui fait perdre de l'argent ou des commandes :
  - variantes en vente a perte une fois les charges deduites ;
  - variantes en vente sans prix d'achat (marge invisible) ;
  - commandes annulees, dont celles annulees pour rupture ;
  - profils de livraison sans aucun mode de livraison a domicile actif.

Le detail part uniquement par e-mail : ce depot est public, et les journaux
comme les artefacts GitHub Actions le sont aussi. Ne jamais y ecrire un prix
d'achat, une marge ou un chiffre d'affaires.
"""

import csv
import html
import io
import os
import smtplib
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

import truffeo_sync as core

TVA = 1.20
TAUX_CHARGES = float(os.environ.get("TAUX_CHARGES") or 0.13)
JOURS = int(os.environ.get("JOURS") or 7)

Q_PRODUITS = """
query($after: String) {
  products(first: 50, after: $after, query: "status:active") {
    pageInfo { hasNextPage endCursor }
    nodes {
      title vendor
      variants(first: 100) {
        nodes { title sku price availableForSale inventoryItem { unitCost { amount } } }
      }
    }
  }
}"""

Q_COMMANDES = """
query($after: String, $q: String!) {
  orders(first: 100, after: $after, query: $q) {
    pageInfo { hasNextPage endCursor }
    nodes {
      name cancelledAt cancelReason
      currentTotalPriceSet { shopMoney { amount } }
      lineItems(first: 5) { nodes { title } }
    }
  }
}"""

Q_LIVRAISON = """
{
  deliveryProfiles(first: 50) {
    nodes {
      name
      productVariantsCount { count }
      profileLocationGroups {
        locationGroupZones(first: 10) {
          nodes { methodDefinitions(first: 10) { nodes { name active } } }
        }
      }
    }
  }
}"""


def paginer(requete, champ, variables=None):
    after, noeuds = None, []
    while True:
        page = core.gql(requete, {**(variables or {}), "after": after})[champ]
        noeuds += page["nodes"]
        if not page["pageInfo"]["hasNextPage"]:
            return noeuds
        after = page["pageInfo"]["endCursor"]


def marge_nette(prix_ttc, achat_ht, taux_charges=TAUX_CHARGES):
    """Marge HT apres charges, avant port."""
    return prix_ttc / TVA * (1 - taux_charges) - achat_ht


def analyser_marges(produits):
    pertes, sans_cout = [], []
    for p in produits:
        for v in p["variants"]["nodes"]:
            if not v["availableForSale"]:
                continue
            prix = float(v["price"])
            cout = (v["inventoryItem"] or {}).get("unitCost")
            achat = float(cout["amount"]) if cout else 0
            ligne = [p["vendor"], p["title"], v["title"], v["sku"] or "", prix]
            if achat <= 0:
                sans_cout.append(ligne)
                continue
            marge = marge_nette(prix, achat)
            if marge < 0:
                pertes.append(ligne + [achat, round(marge, 2)])
    pertes.sort(key=lambda l: l[-1])
    return pertes, sans_cout


def analyser_commandes(commandes):
    annulees = [c for c in commandes if c["cancelledAt"]]
    valides = [c for c in commandes if not c["cancelledAt"]]
    ca = sum(float(c["currentTotalPriceSet"]["shopMoney"]["amount"]) for c in valides)
    return {
        "total": len(commandes),
        "valides": len(valides),
        "annulees": annulees,
        "ruptures": [c for c in annulees if c["cancelReason"] == "INVENTORY"],
        "ca": ca,
        "panier": ca / len(valides) if valides else 0,
    }


def profils_bloques(profils):
    """Profils utilises dont aucun mode actif ne livre le client chez lui."""
    bloques = []
    for p in profils:
        nb = p["productVariantsCount"]["count"]
        if not nb:
            continue
        modes = [m for g in p["profileLocationGroups"]
                 for z in g["locationGroupZones"]["nodes"]
                 for m in z["methodDefinitions"]["nodes"]]
        # Le don a une association n'est pas une livraison au client.
        if not any(m["active"] and "association" not in m["name"].lower() for m in modes):
            bloques.append((p["name"], nb))
    return bloques


def en_csv(entete, lignes):
    f = io.StringIO()
    w = csv.writer(f, delimiter=";")
    w.writerow(entete)
    w.writerows(lignes)
    return f.getvalue().encode("utf-8-sig")


def corps_html(pertes, sans_cout, cmd, bloques):
    e = lambda x: html.escape(str(x))
    if bloques is None:
        livraison = "<p>Non verifie : le jeton Shopify ne permet pas de lire la livraison.</p>"
    elif bloques:
        livraison = "<ul>" + "".join(f"<li>{e(n)} : {q} variante(s)</li>" for n, q in bloques) + "</ul>"
    else:
        livraison = "<p>Aucun.</p>"
    lignes = "".join(
        f"<tr><td>{e(l[1])}</td><td>{e(l[2])}</td><td>{l[4]:.2f}</td><td>{l[5]:.2f}</td><td>{l[6]:.2f}</td></tr>"
        for l in pertes[:40])
    ruptures = "".join(
        f"<li>{e(c['name'])} : {e(', '.join(i['title'] for i in c['lineItems']['nodes']))}</li>"
        for c in cmd["ruptures"])
    return f"""<html><body style="font-family:Arial,sans-serif;font-size:14px">
<h2>Truffeo - controle des {JOURS} derniers jours</h2>
<p><b>{cmd['valides']}</b> commandes valides, <b>{cmd['ca']:.2f} EUR</b> TTC, panier moyen {cmd['panier']:.2f} EUR.<br>
<b>{len(cmd['annulees'])}</b> annulee(s) sur {cmd['total']}, dont {len(cmd['ruptures'])} pour rupture.</p>
<ul>{ruptures}</ul>
<h3>Profils sans livraison a domicile active</h3>{livraison}
<h3>En vente a perte apres {TAUX_CHARGES:.0%} de charges : {len(pertes)}</h3>
<table border="1" cellpadding="5" style="border-collapse:collapse">
<tr><th>Produit</th><th>Variante</th><th>Prix TTC</th><th>Achat HT</th><th>Marge HT</th></tr>{lignes}</table>
<h3>En vente sans prix d'achat : {len(sans_cout)}</h3><p>Liste complete en piece jointe.</p>
</body></html>"""


def envoyer(sujet, corps, pieces):
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = sujet, core.MAIL_FROM or core.SMTP_USER, core.MAIL_TO
    msg.set_content("Rapport au format HTML.")
    msg.add_alternative(corps, subtype="html")
    for nom, contenu in pieces:
        msg.add_attachment(contenu, maintype="text", subtype="csv", filename=nom)
    with smtplib.SMTP(core.SMTP_HOST, core.SMTP_PORT, timeout=45) as s:
        s.starttls()
        s.login(core.SMTP_USER, core.SMTP_PASS)
        s.send_message(msg)


def main():
    if not (core.MAIL_TO and core.SMTP_USER and core.SMTP_PASS):
        raise SystemExit("E-mail non configure : MAIL_TO, SMTP_USER et SMTP_PASS sont requis.")
    depuis = (datetime.now(timezone.utc) - timedelta(days=JOURS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    pertes, sans_cout = analyser_marges(paginer(Q_PRODUITS, "products"))
    cmd = analyser_commandes(paginer(Q_COMMANDES, "orders", {"q": f"created_at:>='{depuis}'"}))
    try:
        bloques = profils_bloques(core.gql(Q_LIVRAISON)["deliveryProfiles"]["nodes"])
    except RuntimeError:
        core.log.warning("Profils de livraison illisibles avec ce jeton : controle ignore.")
        bloques = None
    base = ["marque", "produit", "variante", "sku", "prix_TTC"]
    envoyer(
        f"Truffeo - {cmd['valides']} commandes, {len(cmd['annulees'])} annulee(s), {len(pertes)} vente(s) a perte",
        corps_html(pertes, sans_cout, cmd, bloques),
        [("ventes_a_perte.csv", en_csv(base + ["achat_HT", "marge_HT_apres_charges"], pertes)),
         ("sans_prix_achat.csv", en_csv(base, sans_cout))])
    core.log.info("Controle envoye par e-mail.")


if __name__ == "__main__":
    main()
