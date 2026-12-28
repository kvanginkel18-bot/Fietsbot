#!/usr/bin/env python3
"""Meldt cadeaubonnen op Marktplaats (NL) en 2dehands (BE) die onder de opbrengst bij wissel.nl liggen.

Start:  python3 cadeaubon_bot.py          (blijft draaien)
Test:   python3 cadeaubon_bot.py --test   (stuurt een proefmelding)
"""
import json, os, re, sys, time, urllib.parse, urllib.request
from pathlib import Path

# ---------------- INSTELLINGEN ----------------
NTFY_TOPIC = os.environ.get("NTFY_TOPIC") or "verander-mij"  # op GitHub: secret NTFY_TOPIC
# Merk -> deel van de waarde dat wissel.nl in GELD uitbetaalt.
# 0.70 is een voorzichtige schatting: vraag per merk een bod op wissel.nl en pas aan.
MERKEN = {
    "bol": 0.70,
    "vvv": 0.70,
    "zalando": 0.70,
    "mediamarkt": 0.70,
    "ikea": 0.70,
    "diner": 0.70,
    "fashioncheque": 0.70,
}
MIN_WINST = 5.00       # euro
CONTROLE_ELKE = 300    # seconden; niet lager zetten
SITES = {"Marktplaats": "https://www.marktplaats.nl", "2dehands": "https://www.2dehands.be"}
ZOEKWOORDEN = {"Marktplaats": ["cadeaubon"], "2dehands": ["cadeaubon", "bon cadeau"]}  # NL en FR
# ----------------------------------------------

GEZIEN = Path(__file__).with_name("gezien.json")
BEDRAG = re.compile(
    r"(?:€|\beur\b)\s*(\d{1,4}(?:[.,]\d{1,2})?)"
    r"|(\d{1,4}(?:[.,]\d{1,2})?)\s*(?:,-\s*)?(?:€|euro\b|eur\b)"
    r"|(?:t\.?w\.?v\.?|waarde(?: van)?)\s*:?\s*€?\s*(\d{1,4}(?:[.,]\d{1,2})?)",
    re.I)
OVERSLAAN = re.compile(r"gezocht|inkoop|wij kopen|cherche|korting(?:s)?(?:bon|code)|spaarzegel|\b\d+\s*x\b", re.I)


def bedragen(tekst):
    return {float(next(g for g in m.groups() if g).replace(",", "."))
            for m in BEDRAG.finditer(tekst)}


def beoordeel(ad, basis=SITES["Marktplaats"]):
    """Geeft een dict terug als de advertentie winst lijkt te geven, anders None."""
    titel = ad.get("title", "")
    tekst = titel + " " + ad.get("description", "")
    prijs = ad.get("priceInfo", {})
    if prijs.get("priceType") != "FIXED" or not prijs.get("priceCents"):
        return None  # bieden e.d.: echte prijs onbekend
    if OVERSLAAN.search(tekst):
        return None
    if "wissel" in ad.get("sellerInformation", {}).get("sellerName", "").lower():
        return None
    merken = [m for m in MERKEN if re.search(r"\b" + m, titel, re.I)]
    if len(merken) != 1:
        return None
    waarden = bedragen(titel) or bedragen(tekst)
    if len(waarden) != 1:
        return None  # waarde onduidelijk
    waarde, vraagprijs = waarden.pop(), prijs["priceCents"] / 100
    winst = waarde * MERKEN[merken[0]] - vraagprijs
    if winst < MIN_WINST:
        return None
    return {"merk": merken[0], "waarde": waarde, "prijs": vraagprijs, "winst": winst,
            "verdacht": vraagprijs < 0.5 * waarde,
            "url": basis + ad.get("vipUrl", "")}


def zoek(site, vraag):
    q = urllib.parse.urlencode({"query": vraag, "limit": 30,
                                "sortBy": "SORT_INDEX", "sortOrder": "DECREASING"})
    req = urllib.request.Request(SITES[site] + "/lrp/api/search?" + q,
                                 headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)["listings"]


def meld(titel, tekst, url=None):
    headers = {"Title": titel}
    if url:
        headers["Click"] = url
    req = urllib.request.Request("https://ntfy.sh/" + NTFY_TOPIC,
                                 data=tekst.encode(), headers=headers)
    urllib.request.urlopen(req, timeout=20).close()


def zoekopdrachten():
    return [(site, f"{merk} {woord}") for site, woorden in ZOEKWOORDEN.items()
            for woord in woorden for merk in MERKEN]


def ronde(gezien):
    fouten = 0
    for site, vraag in zoekopdrachten():
        try:
            for ad in zoek(site, vraag):
                item = ad.get("itemId")
                if not item or item in gezien:
                    continue
                t = beoordeel(ad, SITES[site])
                if t:
                    tekst = (f"{t['merk']} op {site}: bon EUR {t['waarde']:.2f} voor EUR {t['prijs']:.2f}, "
                             f"geschatte winst EUR {t['winst']:.2f}")
                    if t["verdacht"]:
                        tekst += "\nLET OP: onder de helft van de waarde, grote kans op oplichting."
                    meld("Cadeaubon met winst", tekst, t["url"])
                    print(tekst, t["url"])
                gezien.add(item)  # pas na een gelukte melding
        except Exception as e:
            fouten += 1
            print(f"Fout bij {site} '{vraag}': {e}", file=sys.stderr)
        time.sleep(3)
    return fouten


if __name__ == "__main__":
    if NTFY_TOPIC.startswith("verander-mij"):
        sys.exit("NTFY_TOPIC ontbreekt: stel de secret op GitHub in (zie README).")
    if "--test" in sys.argv:
        meld("Test", "De cadeaubonbot kan je bereiken.")
        sys.exit("Proefmelding verstuurd.")
    gezien = set(json.loads(GEZIEN.read_text())) if GEZIEN.exists() else set()
    print("Bot draait. Stoppen met Ctrl+C.")
    while True:
        fouten = ronde(gezien)
        GEZIEN.write_text(json.dumps(sorted(gezien)))
        if "--once" in sys.argv:
            sys.exit(1 if fouten == len(zoekopdrachten()) else 0)  # alles mislukt = rood op GitHub
        time.sleep(CONTROLE_ELKE)
