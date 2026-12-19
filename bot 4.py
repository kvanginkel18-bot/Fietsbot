#!/usr/bin/env python3
"""Marktplaats sportfiets-bot.

Controleert Marktplaats op nieuwe advertenties en stuurt een pushmelding
(ntfy en/of Telegram) als een fiets minstens X euro onder de geschatte
marktwaarde wordt aangeboden. Alleen standaardbibliotheek, Python 3.9+.

Gebruik:
    python3 bot.py                 # blijft draaien
    python3 bot.py --test-notify   # stuurt een testmelding
    python3 bot.py --once --dry-run
"""
import argparse
import json
import os
import random
import re
import secrets
import statistics
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlencode

BASE = "https://www.marktplaats.nl"
API = BASE + "/lrp/api/search"
HERE = Path(__file__).resolve().parent

DEFAULT_CONFIG = {
    # Zoektermen. Hoe specifieker (merk/model), hoe betrouwbaarder de marktwaarde.
    "queries": ["full suspension mountainbike", "fully mountainbike", "enduro mountainbike",
                "trail mountainbike", "carbon mountainbike full suspension", "santa cruz mountainbike"],
    # Bronnen: Marktplaats en 2dehands draaien op hetzelfde platform (zelfde zoek-API)
    "sources": [
        {"name": "Marktplaats", "base": "https://www.marktplaats.nl", "l1_category_id": 445},
        {"name": "2dehands", "base": "https://www.2dehands.be", "l1_category_id": 445},
    ],
    "browse_category": True,         # True: hele categorie Fietsen; False: alleen de zoektermen hierboven
    "category_slug": "fietsen-en-brommers",   # advertentie-URL moet dit bevatten (controle op categorie)
    "exclude_url_parts": ["onderdelen", "elektrische", "brommer", "scooter", "kinderfiets"],
    # Alleen deze soorten: subcategorie bevat een van deze delen, OF de titel bevat een van deze woorden
    "include_url_parts": ["mountainbike", "racefiets", "gravel", "sportfiets"],
    "include_words": ["gravel", "mtb", "mountainbike", "racefiets", "fully", "enduro"],
    "pages_per_query": 12,           # aantal pagina's nieuwste advertenties per bron/zoekterm
    "min_discount_eur": 200,         # melden bij >= zoveel euro onder marktwaarde
    "min_discount_pct": 10,          # EN minstens zoveel procent eronder (0 = uitzetten)
    "max_notifications_per_run": 10, # voorkomt een stortvloed
    "min_price_eur": 600,            # goedkopere advertenties negeren (rommel/onderdelen)
    "max_price_eur": 1500,           # alleen fietsen tot dit bedrag melden (0 = geen maximum)
    "min_comparables": 5,            # minimaal zoveel vergelijkbare advertenties nodig
    "poll_minutes": 5,
    "exclude_words": [
        "kinder", "meisjes", "jongens", "gezocht", "gevraagd", "onderdelen",
        "kapot", "defect", "ruil", "elektrisch", "e-bike", "ebike",
        "frameset", "alleen frame", "los frame", "framekit", "trainer",
        "rollen", "helm", "schoenen", "kleding", "fietsdrager", "zwift",
    ],
    # Eigen referentieprijzen overrulen de schatting: alle woorden moeten in de titel staan.
    "reference_prices": {},
    "extra_params": {},              # bv. {"l2CategoryId": 447} om op categorie te filteren
    "notify_existing_on_first_run": False,
    "ntfy": {"server": "https://ntfy.sh", "topic": "", "token": ""},
    "telegram": {"token": "", "chat_id": ""},
}

BRANDS = [
    "giant", "trek", "specialized", "cube", "canyon", "cannondale", "bianchi",
    "merida", "scott", "bmc", "ridley", "cervelo", "cervélo", "focus", "batavus",
    "sparta", "gazelle", "decathlon", "btwin", "van rysel", "orbea", "colnago",
    "pinarello", "wilier", "cinelli", "lapierre", "felt", "fuji", "kuota",
    "basso", "de rosa", "argon", "stevens", "koga", "boardman", "ctm", "rose",
    "look", "ribble", "factor", "cipollini", "time", "storck", "fondriest",
    "santa cruz", "yeti", "pivot", "ibis", "commencal", "nukeproof", "propain",
    "radon", "mondraker", "transition", "ghost", "kona", "norco", "rocky mountain",
    "evil", "bold", "rotwild", "yt", "yt industries", "marin", "devinci", "intense",
]
BRAND_RE = [(b, re.compile(r"(?<![a-z0-9])" + re.escape(b) + r"(?![a-z0-9])")) for b in BRANDS]

STOP = set("""
de het een en of met voor te koop in op van aan maat cm racefiets racefietsen
fiets fietsen gravel gravelbike sportfiets bike bikes carbon aluminium alu
stalen staal nieuw nieuwe als zo goed goede staat perfecte perfect mooie mooi
prachtige heren dames unisex shimano sram campagnolo ultegra dura ace tiagra
sora claris disc rim frame wielen wiel zwart wit blauw rood grijs groen geel
oranje inch mm km compleet complete uitstekende top topstaat aangeboden
verkoop verkocht gebruikt speed speeds
mountainbike mountainbikes mtb fully full suspension fullsuspension mountain
fox rockshox eagle deore slx xt xtr gx nx trail enduro downhill xc marathon
xs xl xxl medium large small
black blue red white green grey gray orange yellow purple pink
""".split())


# Uitvoeringen/uitrustingsniveaus: S-Works en Comp zijn totaal andere prijsklassen
TIERS = set("""works expert comp pro elite sport team factory ltd limited ultimate
cc reserve rc frs x01 xx1 xtr""".split())


def tiers_of(title):
    return {w for w in re.findall(r"[a-z0-9]+", title.lower()) if w in TIERS}


def years_of(title):
    return {int(y) for y in re.findall(r"(?<!\d)(20[0-2]\d)(?!\d)", title)}


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


# --------------------------------------------------------------- config/state
def load_config(path):
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if path.exists():
        user = json.loads(path.read_text(encoding="utf-8"))
        for k, v in user.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
    else:
        cfg["ntfy"]["topic"] = "fietsdeals-" + secrets.token_hex(6)
        path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
        log(f"Nieuwe config aangemaakt: {path}")
        log(f"Abonneer in de ntfy-app op topic: {cfg['ntfy']['topic']}")
    if os.environ.get("NTFY_TOPIC"):
        cfg["ntfy"]["topic"] = os.environ["NTFY_TOPIC"].strip()
    if not cfg["ntfy"]["topic"] and not cfg["telegram"]["token"]:
        sys.exit("Stel in config.json een ntfy-topic of Telegram-token in.")
    return cfg


def load_state(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"seen": {}}


def save_state(path, state):
    cutoff = time.time() - 30 * 86400
    state["seen"] = {k: t for k, t in state["seen"].items() if t > cutoff}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state), encoding="utf-8")
    os.replace(tmp, path)


# ------------------------------------------------------------------- notify
def http(url, data=None, headers=None, timeout=20):
    req = urllib.request.Request(url, data=data, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


class Notifier:
    def __init__(self, cfg, dry):
        self.cfg, self.dry = cfg, dry

    def send(self, title, body, url=None, priority="high"):
        if self.dry:
            print(f"\n[DRY-RUN MELDING] {title}\n{body}\n{url or ''}\n")
            return
        n, t = self.cfg["ntfy"], self.cfg["telegram"]
        if n["topic"]:
            headers = {"Title": title.encode("ascii", "replace").decode(),
                       "Priority": priority, "Tags": "bike"}
            if url:
                headers["Click"] = url
            if n.get("token"):
                headers["Authorization"] = "Bearer " + n["token"]
            try:
                http(f"{n['server'].rstrip('/')}/{n['topic']}", body.encode("utf-8"), headers)
            except Exception as e:
                log(f"ntfy mislukt: {e}")
        if t["token"] and t["chat_id"]:
            payload = json.dumps({"chat_id": t["chat_id"],
                                  "text": f"{title}\n{body}\n{url or ''}"}).encode()
            try:
                http(f"https://api.telegram.org/bot{t['token']}/sendMessage", payload,
                     {"Content-Type": "application/json"})
            except Exception as e:
                log(f"Telegram mislukt: {e}")


# ------------------------------------------------------------ marktplaats
def normalize(raw, source=None):
    pi = raw.get("priceInfo") or {}
    cents = pi.get("priceCents") or 0
    fixed = str(pi.get("priceType") or "").upper() == "FIXED" and cents > 0
    vip = raw.get("vipUrl") or ""
    ident = str(raw.get("itemId") or vip)
    if not ident:
        return None
    base = source["base"] if source else BASE
    name = source["name"] if source else "Marktplaats"
    return {
        "source": name,
        "id": f"{name}:{ident}",
        "title": (raw.get("title") or "").strip(),
        "price": cents / 100 if fixed else None,
        "url": vip if vip.startswith("http") else base.rstrip("/") + vip,
        "city": (raw.get("location") or {}).get("cityName") or "",
    }


def fetch_listings(base, query, l1, pages, extra):
    out, offset = [], 0
    for _ in range(pages):
        params = {"limit": 100, "offset": offset,
                  "sortBy": "SORT_INDEX", "sortOrder": "DECREASING", **extra}
        if query:
            params["query"] = query
        if l1:
            params["l1CategoryId"] = l1
        raw = http(base.rstrip("/") + "/lrp/api/search?" + urlencode(params), headers={
            "User-Agent": "Mozilla/5.0 (compatible; persoonlijke-fietsalert/1.0)",
            "Accept": "application/json", "Accept-Language": "nl-NL,nl;q=0.9"})
        listings = json.loads(raw).get("listings") or []
        if not listings:
            break
        out += listings
        offset += len(listings)          # werkt ook als de site minder dan 100 per pagina geeft
        time.sleep(random.uniform(1.5, 3.0))   # beleefd blijven
    return out


def gather(cfg, sample=None):
    """Geeft [(bron, [ruwe advertenties])]."""
    groups = []
    if sample:
        data = json.loads(Path(sample).read_text(encoding="utf-8"))
        if "sources" in data:
            return [(src, data["sources"].get(src["name"], [])) for src in cfg["sources"]]
        return [(cfg["sources"][0], data["listings"])]
    last_err = None
    for src in cfg["sources"]:
        l1 = src.get("l1_category_id")
        jobs = [(None, l1)] if cfg["browse_category"] else [(q, l1) for q in cfg["queries"]]
        raws = []
        for q, cat in jobs:
            try:
                raws += fetch_listings(src["base"], q, cat, cfg["pages_per_query"], cfg["extra_params"])
            except Exception as e:
                last_err = e
                log(f"{src['name']} '{q or 'hele categorie'}' mislukt: {e}")
            time.sleep(random.uniform(1.5, 3.0))
        groups.append((src, raws))
    if not any(r for _, r in groups) and last_err:
        raise last_err
    return groups


# ------------------------------------------------------------- waardering
def brand_of(title):
    for b, rx in BRAND_RE:
        if rx.search(title):
            return b
    return None


_tok_cache = {}


def model_tokens(title, brand):
    key = (title, brand)
    if key not in _tok_cache:
        words = re.findall(r"[a-z0-9]+", title.lower())
        brand_words = set((brand or "").split())
        _tok_cache[key] = {w for w in words
                           if w not in STOP and w not in TIERS and w not in brand_words
                           and not w.isdigit() and len(w) >= 2}
    return _tok_cache[key]


def find_reference(item, pool, cfg):
    """Geeft (marktwaarde, uitleg, aantal_vergelijkbaar) of None."""
    t = item["title"].lower()
    for key, val in cfg["reference_prices"].items():
        if all(w in t for w in key.lower().split()):
            return float(val), f"jouw referentieprijs voor '{key}'", 0
    brand = brand_of(t)
    toks = model_tokens(t, brand)
    need = min(2, max(len(toks), 1)) if brand else 2
    tiers = tiers_of(t)
    years = years_of(t)
    prices = []
    for o in pool:
        if o["id"] == item["id"]:
            continue
        ot = o["title"].lower()
        if brand and brand_of(ot) != brand:
            continue
        if tiers and tiers_of(ot) != tiers:
            continue
        oy = years_of(ot)
        if years and oy and min(abs(a - b) for a in years for b in oy) > 1:
            continue                      # ander bouwjaar = andere generatie/prijs
        if len(toks & model_tokens(ot, brand)) >= need:
            prices.append(o["price"])
    if len(prices) < cfg["min_comparables"]:
        return None
    q1, _, q3 = statistics.quantiles(prices, n=4)
    if q1 > 0 and q3 / q1 > 1.8:          # te grote prijsspreiding: schatting onbetrouwbaar
        return None
    return statistics.median(prices), f"mediaan van {len(prices)} vergelijkbare advertenties", len(prices)


def usable(item, cfg):
    if item["price"] is None or item["price"] < cfg["min_price_eur"]:
        return False
    t = item["title"].lower()
    return not any(w in t for w in cfg["exclude_words"])


# ------------------------------------------------------------------ cyclus
def run_cycle(cfg, state, notifier, sample=None):
    items, seen_ids = [], set()
    for src, raws in gather(cfg, sample):
        kept = 0
        for r in raws:
            n = normalize(r, src)
            if not n or n["id"] in seen_ids:
                continue
            if cfg["category_slug"]:
                head, sep, tail = n["url"].partition(cfg["category_slug"] + "/")
                if not sep:
                    continue                  # niet in de fietscategorie
                sub = tail.split("/")[0]      # subcategorie, bv. fietsonderdelen
                if any(x in sub for x in cfg["exclude_url_parts"]):
                    continue
                inc, words = cfg["include_url_parts"], cfg["include_words"]
                if inc and not (any(x in sub for x in inc)
                                or any(w in n["title"].lower() for w in words)):
                    continue                  # bv. stads- of bakfiets
            seen_ids.add(n["id"])
            items.append(n)
            kept += 1
        log(f"{src['name']}: {len(raws)} opgehaald, {kept} in fietscategorie")
        if raws and not kept:
            log(f"LET OP: {src['name']} gaf geen fietsen terug; l1_category_id klopt mogelijk niet")

    pools = {}
    for i in items:
        if usable(i, cfg):
            pools.setdefault(i["source"], []).append(i)
    sig = [cfg["browse_category"], [] if cfg["browse_category"] else list(cfg["queries"]),
           [f"{x['name']}:{x.get('l1_category_id')}" for x in cfg["sources"]],
           list(cfg["include_url_parts"]), list(cfg["include_words"])]
    first_run = not state["seen"] or state.get("queries") != sig
    now, deals = time.time(), 0
    for it in items:
        if it["id"] in state["seen"]:
            continue
        state["seen"][it["id"]] = now
        if first_run and not cfg["notify_existing_on_first_run"]:
            continue
        if not usable(it, cfg):
            continue
        if cfg["max_price_eur"] and it["price"] > cfg["max_price_eur"]:
            continue
        ref = find_reference(it, pools.get(it["source"], []), cfg)
        if not ref:
            continue
        value, why, _ = ref
        discount = value - it["price"]
        if discount < cfg["min_discount_eur"] or discount < value * cfg["min_discount_pct"] / 100:
            continue
        if deals >= cfg["max_notifications_per_run"]:
            log(f"Limiet bereikt, overgeslagen: {it['title']}")
            continue
        deals += 1
        warn = ""
        if it["price"] < 0.4 * value:
            warn = "\nLet op: verdacht goedkoop. Kans op defect of oplichting; nooit vooruitbetalen."
        body = (f"{it['title']}\n"
                f"Vraagprijs: EUR {it['price']:.0f}\n"
                f"Marktwaarde: ca. EUR {value:.0f} ({why}, {it['source']})\n"
                f"Dus EUR {discount:.0f} eronder"
                + (f"\nPlaats: {it['city']}" if it["city"] else "") + warn)
        notifier.send(f"Fietsdeal {it['source']}: EUR {discount:.0f} onder marktwaarde", body, it["url"])
        log(f"DEAL: {it['title']} EUR {it['price']:.0f} (-{discount:.0f})")
    state["queries"] = sig
    log(f"{len(items)} advertenties bekeken, {sum(len(p) for p in pools.values())} bruikbaar, {deals} deals gemeld")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=str(HERE / "config.json"))
    ap.add_argument("--state", default=str(HERE / "state.json"))
    ap.add_argument("--once", action="store_true", help="één controle en stoppen")
    ap.add_argument("--dry-run", action="store_true", help="meldingen alleen printen")
    ap.add_argument("--test-notify", action="store_true")
    ap.add_argument("--sample", help="lees listings uit een JSON-bestand i.p.v. Marktplaats (test)")
    args = ap.parse_args()

    cfg = load_config(Path(args.config))
    state_path = Path(args.state)
    state = load_state(state_path)
    notifier = Notifier(cfg, args.dry_run)

    if args.test_notify:
        notifier.send("Testmelding fietsbot", "Als je dit ziet, werkt de bot.", BASE)
        return

    fails, alerted = 0, False
    while True:
        try:
            run_cycle(cfg, state, notifier, args.sample)
            if not state.get("pinged") and not args.dry_run:
                notifier.send("Fietsbot actief", "De bot draait en kan meldingen sturen.", BASE, priority="default")
                state["pinged"] = True
            save_state(state_path, state)
            fails, alerted = 0, False
        except Exception as e:
            fails += 1
            log(f"Fout ({fails}x): {e}")
            if fails >= 5 and not alerted:
                notifier.send("Fietsbot heeft een storing",
                              f"Al {fails} keer geen data van Marktplaats: {e}", priority="default")
                alerted = True
        if args.once:
            break
        time.sleep(cfg["poll_minutes"] * 60 * random.uniform(0.8, 1.2) * min(fails + 1, 6))


if __name__ == "__main__":
    main()
