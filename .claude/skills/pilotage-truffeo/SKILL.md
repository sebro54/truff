---
name: pilotage-truffeo
description: Analyser et faire progresser la boutique Trufféo (ventes, marge, trafic, conversion, livraison, publicité, plan de croissance). À utiliser pour toute demande du type « booste la boutique », « comment vendre plus », « où en est-on », bilan ou objectif de chiffre d'affaires.
---

# Pilotage Trufféo

Ce dépôt est public : ne jamais y écrire de chiffre d'affaires, prix d'achat, marge ou donnée client. Les chiffres vont dans la réponse ou dans un artefact privé.

## Méthode

1. Partir des données réelles, pas de conseils génériques. Lire ventes, sessions, commandes et marges avant de proposer quoi que ce soit.
2. Classer les actions dans cet ordre : pertes et blocages, puis conversion, puis trafic, puis catalogue. Ne pas payer de trafic vers une boutique qui perd de l'argent ou annule des commandes.
3. Donner pour chaque action le chiffre qui la justifie et celui qui dira si elle a marché.
4. Confronter tout objectif au calcul : visites × conversion × panier moyen. Dire franchement s'il est hors de portée.
5. Au plus trois priorités à la fois. Demander un oui avant de modifier des prix, des statuts, la livraison ou le thème en ligne.

## Pièges de mesure

- **Trafic** : une grande partie des sessions vient de robots (ordinateur, États-Unis, pages `/en`, paiement atteint sans ajout au panier). Mesurer la conversion avec `WHERE session_country = 'France'`.
- **Marge** : le `gross_profit` de Shopify ignore les ventes sans prix d'achat. Calculer la marge seulement sur les lignes dont `unitCost` est renseigné, et indiquer la part couverte.
- **Prix** : les prix sont TTC, les achats HT. Marge = prix ÷ 1,2 − achat − 13 % de charges sur le prix HT − port non refacturé.
- **Prix d'achat** : `unitCost` peut être faux ou ancien, avec ou sans transport selon les fiches. Avant de proposer un changement de prix, le vérifier sur la facture fournisseur (`list_supplier_invoices` puis `get_attachment` dans Qonto, ou Gmail si la lecture est disponible). Sans facture, demander à Séb et ne pas annoncer de perte.
- **Croquettes Chadog** : les Opti Life (références O17xx) viennent de Chadog même si la marque affichée est « Versele-Laga ». Elles restent en vente avec la livraison normale (Profil général). Identifier le fournisseur par la référence, pas par la marque.
- **Port refacturé** : ajouter le port payé par le client (TTC ÷ 1,2) avant de conclure à une perte.
- **Couveuses** : gros chiffre d'affaires, faible marge. Toujours les présenter à part, sinon elles masquent le reste.
- **Commandes** : retirer les annulations, et distinguer rupture (`INVENTORY`) et autres motifs.
- **Stock** : un stock à 0 non suivi reste vendable. Se fier à `availableForSale`, pas à `inventory_total`.
- **Thème** : `theme_bash` et `theme_screenshot` peuvent montrer une copie ancienne du thème en ligne. Vérifier avec `theme { files }` en GraphQL et comparer `updatedAt` avant d'affirmer ce que voit un client. Un `rebase` met la copie à jour.
- **Livraison** : comparer le tarif des dernières commandes réelles, la politique de livraison, les textes du thème (`locales/fr.json`, `tf_delivery`) et les profils. Ils divergent souvent.
- **Export en masse** : le connecteur ne donne pas l'adresse du fichier. Paginer par 100, ou utiliser `audit_boutique.py`.

## Contrôles à chaque bilan

- Ventes par mois sur 12 mois, puis par famille : couveuses, Vetbed, reste
- Sessions France : ajout au panier, paiement atteint, achat
- Sources : Google gratuit (`sag_organic`), ChatGPT, e-mail, publicité
- Part de commandes annulées pour rupture
- Part de clients qui recommandent
- Paniers abandonnés : montant et poids du port dans le total
- Variantes vendues à perte ou sans prix d'achat
- Profils de livraison sans mode à domicile actif

`audit_boutique.py` envoie chaque lundi par e-mail les contrôles de marge, d'annulation et de livraison.

## Fiches produits

Pour les prix, statuts et textes, suivre le skill `fiche-produit-truffeo`. Ses règles l'emportent.
