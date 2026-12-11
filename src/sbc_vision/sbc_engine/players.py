"""Cartes : catalogue FUTBIN, prix SQLite et exemplaires du club."""

import json
import math
import re
import sqlite3
import subprocess
import time
import unicodedata
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from bs4 import BeautifulSoup

from .models import Candidate, CardObservation, CardReading, ClubItem

BASE_URL = "https://www.futbin.com"
EA_RATINGS_URL = "https://www.ea.com/games/ea-sports-fc/ratings"
ATTRIBUTION = f"Données de prix : FUTBIN — {BASE_URL}/"
ENTITY_DIRECTORIES = {"club": "clubs", "league": "leagues", "nation": "nations"}
BASE_STATS = {
    "PAC": "BasePace",
    "SHO": "BaseShooting",
    "PAS": "BasePassing",
    "DRI": "BaseDribbling",
    "DEF": "BaseDefending",
    "PHY": "BasePhysicality",
    "DIV": "BaseDiving",
    "HAN": "BaseHandling",
    "KIC": "BaseKicking",
    "REF": "BaseReflexes",
    "SPD": "BaseSpeed",
    "POS": "BasePositioning",
}


def nested(data, *path):
    for key in path:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def import_file(db, path):
    """Lire un export normalisé autorisé, en conservant les dates et les prix inconnus."""
    payload = json.loads(Path(path).read_text())
    cards = payload.get("cards") if isinstance(payload, dict) else None
    if not isinstance(cards, list) or not cards:
        raise ValueError("Le fichier doit contenir une liste non vide nommée cards.")
    if len({c["id"] for c in cards}) != len(cards):
        raise ValueError("Plusieurs lignes portent le même identifiant de version.")
    for card in cards:
        if datetime.fromisoformat(card["observed_at"]).tzinfo is None:
            raise ValueError("Chaque date de collecte doit préciser son fuseau horaire.")
        aliases = card.get("aliases", [])
        if not isinstance(aliases, list) or any(
            not isinstance(name, str) or not name.strip() for name in aliases
        ):
            raise ValueError("Les alias doivent être une liste de noms non vides.")
        for market in ("ps", "pc"):
            price = card["prices"].get(market)
            # Le modèle contrôle les types ; les dates ne sont jamais remplacées par aujourd'hui.
            Candidate(
                key="check",
                card_id=card["id"],
                owned=False,
                value=price,
                is_totw=card.get("is_totw"),
                club_id=card.get("club_id"),
                card_level=card.get("card_level"),
                item_score=card.get("item_score"),
                chemistry_kind=card.get("chemistry_kind", "unsupported"),
                max_quantity=card.get("market_quantity", 1),
                **{
                    k: card[k]
                    for k in (
                        "base_id",
                        "name",
                        "rating",
                        "positions",
                        "nation_id",
                        "league_id",
                        "is_rare",
                        "source_url",
                        "observed_at",
                    )
                },
            )
        card["prices"] = {m: card["prices"].get(m) for m in ("ps", "pc")}
    old = {
        json.loads(r["data"])["source_url"].startswith("urn:sbc-vision:synthetic:")
        for r in db.execute("SELECT data FROM cards")
    }
    new = {c["source_url"].startswith("urn:sbc-vision:synthetic:") for c in cards}
    if len(old | new) > 1:
        raise ValueError("Conserver les données fictives et réelles dans des bases distinctes.")
    save_cards(db, cards)
    return len(cards)


def open_database(path: str | Path) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row  # Permet de lire une colonne par son nom.
    db.execute("PRAGMA foreign_keys = ON")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS pages (
            quality TEXT NOT NULL, number INTEGER NOT NULL, ids TEXT NOT NULL,
            last_page INTEGER NOT NULL, observed_at TEXT, PRIMARY KEY(quality, number)
        );
        CREATE TABLE IF NOT EXISTS cards (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL, rating INTEGER NOT NULL,
            data TEXT NOT NULL, observed_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS cards_rating ON cards(rating);
        CREATE TABLE IF NOT EXISTS catalogue_entities (
            kind TEXT NOT NULL, id INTEGER NOT NULL, name TEXT NOT NULL,
            player_count INTEGER NOT NULL DEFAULT 0 CHECK(player_count >= 0),
            PRIMARY KEY (kind, id, name)
        );
        CREATE TABLE IF NOT EXISTS ea_club_rosters (
            club_id INTEGER NOT NULL, league_id INTEGER NOT NULL, player_ids TEXT NOT NULL,
            PRIMARY KEY (club_id, league_id)
        );
        CREATE TABLE IF NOT EXISTS ea_catalogue_players (
            card_id INTEGER PRIMARY KEY REFERENCES cards(id), player_id INTEGER
        );
        CREATE TABLE IF NOT EXISTS prices (
            card_id INTEGER NOT NULL REFERENCES cards(id), market TEXT NOT NULL,
            credits INTEGER CHECK(credits > 0), observed_at TEXT NOT NULL,
            source_url TEXT NOT NULL, PRIMARY KEY(card_id, market, observed_at),
            CHECK(market IN ('ps', 'pc'))
        );
    """)
    if "quality" not in {row[1] for row in db.execute("PRAGMA table_info(pages)")}:
        # Conserver l'ancien index dans le filtre général, sans toucher aux cartes ni aux prix.
        with db:
            db.execute("BEGIN")
            db.execute("ALTER TABLE pages RENAME TO pages_old")
            db.execute(
                "CREATE TABLE pages (quality TEXT NOT NULL, number INTEGER NOT NULL, "
                "ids TEXT NOT NULL, last_page INTEGER NOT NULL, PRIMARY KEY(quality, number))"
            )
            db.execute("INSERT INTO pages SELECT 'all', number, ids, last_page FROM pages_old")
            db.execute("DROP TABLE pages_old")
    if "observed_at" not in {row[1] for row in db.execute("PRAGMA table_info(pages)")}:
        # L'âge des anciens index est inconnu : ils seront relus, sans perdre les cartes.
        db.execute("ALTER TABLE pages ADD COLUMN observed_at TEXT")
    if "player_count" not in {r[1] for r in db.execute("PRAGMA table_info(catalogue_entities)")}:
        db.execute(
            "ALTER TABLE catalogue_entities ADD COLUMN player_count INTEGER NOT NULL DEFAULT 0"
        )
    db.execute("""
        CREATE TABLE IF NOT EXISTS club_items (
            instance_id TEXT PRIMARY KEY, card_id INTEGER NOT NULL REFERENCES cards(id),
            protected INTEGER NOT NULL CHECK(protected IN (0, 1)),
            tradeable INTEGER CHECK(tradeable IN (0, 1)),
            source_observation TEXT NOT NULL, last_seen_at TEXT NOT NULL
        )
        """)
    if "item_score" not in {row[1] for row in db.execute("PRAGMA table_info(club_items)")}:
        db.execute("ALTER TABLE club_items ADD COLUMN item_score INTEGER CHECK(item_score > 0)")
    return db


def save_page(db: sqlite3.Connection, number: int, ids: list[int], last_page: int, quality="all"):
    # Ce point de reprise permet de retrouver les cartes même si le téléchargement échoue.
    with db:
        db.execute(
            "INSERT OR REPLACE INTO pages VALUES (?, ?, ?, ?, ?)",
            (quality, number, json.dumps(ids), last_page, datetime.now(UTC).isoformat()),
        )


def save_cards(db: sqlite3.Connection, cards: list[dict]):
    # Tout le lot est enregistré ensemble, ou annulé si une écriture échoue.
    with db:
        for card in cards:
            db.execute(
                """INSERT INTO cards VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET name=excluded.name, rating=excluded.rating,
                   data=excluded.data, observed_at=excluded.observed_at""",
                (
                    card["id"],
                    card["name"],
                    card["rating"],
                    json.dumps(card, ensure_ascii=False),
                    card["observed_at"],
                ),
            )
            # On conserve les séries du fournisseur séparément et on date chaque relevé.
            db.executemany(
                "INSERT OR IGNORE INTO prices VALUES (?, ?, ?, ?, ?)",
                [
                    (card["id"], market, price, card["observed_at"], card["source_url"])
                    for market, price in card["prices"].items()
                ],
            )


class Futbin:
    def __init__(self, http: httpx.Client, interval: float = 2):
        self.http = http
        self.interval = max(2, interval)
        self.last_request = 0.0

    def get(self, path: str, params=None) -> httpx.Response:
        # On espace les requêtes, y compris entre deux lots de cartes.
        time.sleep(max(0, self.interval - (time.monotonic() - self.last_request)))
        self.last_request = time.monotonic()
        response = self.http.get(path, params=params)
        response.raise_for_status()  # Un refus HTTP arrête l'import, sans contournement.
        return response

    def page(
        self, number: int, *, quality="all", search=None, max_price=None
    ) -> tuple[list[int], int]:
        if quality not in {"all", "gold", "silver", "bronze"}:
            raise ValueError("Qualité de catalogue inconnue.")
        params = {"page": number}
        if max_price is not None:
            if type(max_price) is not int or not 1 <= max_price <= 1_000_000_000:
                raise ValueError("Plafond de prix entier et positif.")
            # Prioriser les achats abordables plutôt que les premières cartes classées par note.
            params.update(pc_price=f"1-{max_price}", sort="pc_price", order="asc")
        if quality != "all":
            params["version"] = quality
        if search is not None:
            if not any(c.isalpha() for c in search):
                raise ValueError("Le nom recherché doit contenir des lettres.")
            params["search"] = search
        html = self.get("/27/players", params).text
        soup = BeautifulSoup(html, "html.parser")
        ids = []
        for link in soup.select("tr.player-row a.player-row-playercard[href]"):
            match = re.match(r"^/27/player/(\d+)(?:/|$)", link["href"])
            if match:
                ids.append(int(match[1]))
        # Une carte peut apparaître dans les versions mobile et bureau du tableau.
        ids = list(dict.fromkeys(ids))
        if not ids:
            # Une table vide est un résultat absent ; une page non reconnue reste une erreur.
            if (search or max_price is not None) and soup.select_one(
                "table.players-table tbody:empty"
            ):
                return [], number
            raise ValueError(f"Page {number} sans cartes : le format FUTBIN a peut-être changé.")
        pages = [number]
        for link in soup.select("a.pagination-button[href]"):
            value = parse_qs(urlsplit(link["href"]).query).get("page", [])
            if value and value[0].isdigit():
                pages.append(int(value[0]))
        return ids, max(pages)

    def cards(self, ids: list[int]) -> list[dict]:
        if not 1 <= len(ids) <= 60:
            raise ValueError("Un lot doit contenir entre 1 et 60 identifiants.")
        # Le même paramètre est répété pour demander plusieurs cartes d'un coup.
        response = self.get("/siteapi/27/get-squad", [("playerCardIds", i) for i in ids])
        players = response.json()["squadPlayerData"]
        if set(players) != {str(i) for i in ids}:
            raise ValueError("Lot FUTBIN incomplet : aucune carte de ce lot n'a été enregistrée.")
        observed_at = datetime.now(UTC).isoformat()
        cards = [normalize(players[str(i)], observed_at) for i in ids]
        if [card["id"] for card in cards] != ids:
            raise ValueError("Les identifiants reçus ne correspondent pas aux cartes demandées.")
        return cards

    def entities(self, kind):
        path = f"/27/{ENTITY_DIRECTORIES[kind]}"
        soup = BeautifulSoup(self.get(path).text, "html.parser")
        entries = set()
        for row in soup.select("table tr[data-filter-search-key]"):
            link = row.select_one("td:first-child a[href]")
            if not link:
                continue
            match = re.fullmatch(rf"{path}/([1-9]\d*)(?:/.*)?", urlsplit(link["href"]).path)
            if match and (name := link.get_text(" ", strip=True)):
                count_cell = row.select_one("td:nth-child(2)[data-sorting]")
                count = count_cell["data-sorting"] if count_cell else ""
                if not count.isdecimal():
                    raise ValueError(f"Nombre de joueurs illisible dans {path} pour « {name} ».")
                entries.add((int(match[1]), name, int(count)))
        if not entries:
            raise ValueError(f"Annuaire FUTBIN illisible : {path}.")
        return entries


class ChromeFutbin(Futbin):
    """Import local via un onglet public FUTBIN ouvert normalement dans Chrome (macOS)."""

    def get(self, path, params=None):
        if path not in {"/27/players", "/siteapi/27/get-squad"} and path not in {
            f"/27/{directory}" for directory in ENTITY_DIRECTORIES.values()
        }:
            raise ValueError("Cette route ne fait pas partie du catalogue public attendu.")
        script = """on run argv
            tell application "Google Chrome"
                repeat with w in windows
                    repeat with t in tabs of w
                        if URL of t starts with "https://www.futbin.com/27/" then
                            return execute t javascript item 1 of argv
                        end if
                    end repeat
                end repeat
            end tell
            error "Ouvrir https://www.futbin.com/27/players dans Chrome."
        end run"""

        def evaluate(js):
            try:
                return subprocess.run(
                    ["osascript", "-e", script, js],
                    capture_output=True,
                    text=True,
                    check=True,
                    timeout=10,
                ).stdout.strip()
            except (OSError, subprocess.SubprocessError) as exc:
                raise ValueError(
                    "Ouvrir FUTBIN dans Chrome et autoriser JavaScript via AppleScript."
                ) from exc

        time.sleep(max(0, self.interval - (time.monotonic() - self.last_request)))
        self.last_request = time.monotonic()
        url, key = path + "?" + urlencode(params or {}, doseq=True), "sbc_" + uuid.uuid4().hex
        evaluate(
            f"(()=>{{window[{json.dumps(key)}]=null;fetch({json.dumps(url)})"
            f".then(async r=>window[{json.dumps(key)}]={{status:r.status,text:await r.text()}})"
            f".catch(()=>window[{json.dumps(key)}]={{status:502,text:''}});return 'started'}})()"
        )
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            value = evaluate(f"JSON.stringify(window[{json.dumps(key)}])")
            if value and value != "null":
                result = json.loads(value)
                evaluate(f"delete window[{json.dumps(key)}];'cleared'")
                response = httpx.Response(
                    result["status"],
                    text=result["text"],
                    request=httpx.Request("GET", BASE_URL + url),
                )
                response.raise_for_status()
                return response
            time.sleep(0.2)
        raise TimeoutError("Le catalogue public n'a pas répondu dans Chrome.")


def normalize(raw: dict, observed_at: str) -> dict:
    """Garde les champs utiles, sans les images ni les gros blocs d'affichage."""
    prices = {}
    for market in ("ps", "pc"):
        price = ((raw.get("price") or {}).get(market) or {}).get("price")
        # Un prix nul, absent ou invalide reste inconnu ; il ne vaut pas zéro crédit.
        prices[market] = price if type(price) is int and price > 0 else None
    position = raw["position"]["value"]
    positions = [position] + [item["position"]["value"] for item in raw["possiblePositions"]]
    # Le score doit être explicite et cohérent, jamais déduit de la note seule.
    values = [raw.get("itemScore"), nested(raw, "statsCard", "itemScore")]
    values += [nested(p, "priceBox", "itemScore") for p in (raw.get("price") or {}).values()]
    scores = {
        int(v)
        for v in values
        if (type(v) is int or (isinstance(v, str) and re.fullmatch(r"[0-9]{1,10}", v)))
        and 0 < int(v) <= 1_000_000_000
    }
    portrait = nested(raw, "statsCard", "playerImages", "playerImage", "fixed", "url", "image1x")
    player_id = re.match(
        r"^https://cdn\d*\.futbin\.com/content/fifa27/img/players/([1-9]\d*)\.png(?:\?|$)",
        portrait if isinstance(portrait, str) else "",
    )
    return {
        "id": raw["id"]["playerCardId"]["value"],
        "base_id": raw["baseId"]["value"],
        "ea_player_id": int(player_id[1]) if player_id else None,
        "name": raw["statsCard"]["title"],
        # Le nom imprimé sur la carte peut être plus court que le nom complet.
        "aliases": sorted(
            {
                name.strip()
                for name in (raw.get("playerName"), nested(raw, "statsCard", "cardname"))
                if isinstance(name, str) and name.strip()
            }
        ),
        "rating": raw["playerRating"],
        "position": position,
        "positions": list(dict.fromkeys(positions)),
        "club_id": raw["clubId"]["value"],
        "league_id": raw["leagueId"]["value"],
        "nation_id": raw["nationId"]["value"],
        "rare_type": raw["rareType"],
        "is_rare": raw["isRare"],
        "chemistry_kind": "standard" if raw["rareType"] in (0, 1) else "unsupported",
        "nation_name": nested(raw, "statsCard", "nationImage", "fixed", "name"),
        "league_name": nested(raw, "statsCard", "leagueImage", "image", "fixed", "name"),
        "club_name": nested(raw, "statsCard", "clubImage", "image", "fixed", "name"),
        "item_score": next(iter(scores)) if len(scores) == 1 else None,
        "card_level": raw["cardLevel"],
        "untradeable": raw["untradeable"],
        "stats": raw["playerStats"],
        "prices": prices,
        "source_url": BASE_URL + raw["playerLocation"]["url"],
        "observed_at": observed_at,
    }


def import_entities(db, source):
    # Un annuaire illisible ne remplace jamais le dernier import complet.
    directories = {kind: source.entities(kind) for kind in ENTITY_DIRECTORIES}
    with db:
        db.execute("DELETE FROM catalogue_entities")
        db.executemany(
            "INSERT INTO catalogue_entities (kind, id, name, player_count) VALUES (?, ?, ?, ?)",
            (
                (kind, identifier, name, player_count)
                for kind, entries in directories.items()
                for identifier, name, player_count in entries
            ),
        )
    return {
        kind: len({identifier for identifier, _, _ in rows}) for kind, rows in directories.items()
    }


def import_catalog(
    db, source, pages=2, ids=None, refresh=False, max_age=24, *, quality="all", max_price=None
):
    if pages < 1 or not math.isfinite(max_age) or max_age < 0:
        raise ValueError("Pages positives et durée de cache finie, positive ou nulle.")
    if quality not in {"all", "gold", "silver", "bronze"} or (ids and quality != "all"):
        raise ValueError("Choisir une qualité valide ; les identifiants ciblés utilisent all.")
    if max_price is not None and (
        type(max_price) is not int or not 1 <= max_price <= 1_000_000_000 or ids
    ):
        raise ValueError("Le plafond de prix positif s'applique uniquement aux pages du catalogue.")
    cache_key = quality if max_price is None else f"{quality}:pc:{max_price}"
    now = datetime.now(UTC)
    cutoff = (now - timedelta(hours=max_age)).isoformat()
    # Les cartes encore fraîches sont réutilisées plutôt que téléchargées à nouveau.
    fresh = {
        row["id"]
        for row in db.execute(
            "SELECT id FROM cards WHERE "
            "julianday(observed_at) BETWEEN julianday(?) AND julianday(?) AND "
            "(? = 'all' OR json_extract(data, '$.card_level') = ?)",
            (cutoff, now.isoformat(), quality, quality.upper()),
        )
    }
    if refresh or max_age == 0:
        fresh.clear()
    imported = 0
    previous_ids = None
    for number in range(1, (1 if ids else pages) + 1):
        last_page = number
        if ids:
            page_ids = list(dict.fromkeys(ids))
        else:
            cached = db.execute(
                "SELECT * FROM pages WHERE quality = ? AND number = ? "
                "AND julianday(observed_at) BETWEEN julianday(?) AND julianday(?)",
                (cache_key, number, cutoff, now.isoformat()),
            ).fetchone()
            if cached and not refresh and max_age > 0:
                page_ids, last_page = json.loads(cached["ids"]), cached["last_page"]
            else:
                filters = {} if max_price is None else {"max_price": max_price}
                page_ids, last_page = source.page(number, quality=quality, **filters)
                if page_ids == previous_ids:
                    raise ValueError("FUTBIN répète la même page : import arrêté.")
                save_page(db, number, page_ids, last_page, cache_key)
            previous_ids = page_ids
        pending = [card_id for card_id in page_ids if card_id not in fresh]
        for start in range(0, len(pending), 60):
            cards = source.cards(pending[start : start + 60])
            if quality != "all" and any(c.get("card_level") != quality.upper() for c in cards):
                raise ValueError("Le lot reçu ne correspond pas à la qualité demandée.")
            save_cards(db, cards)
            fresh.update(card["id"] for card in cards)
            imported += len(cards)
        print(
            f"Page {quality} {number}/{last_page} : {len(pending)} cartes importées, "
            f"{len(page_ids) - len(pending)} en cache."
        )
        if number >= last_page:
            break
    return imported


def normalize_name(name: str) -> str:
    # « José Test » et « jose-test » se comparent sans accents ni ponctuation.
    return "".join(c for c in unicodedata.normalize("NFKD", name.casefold()) if c.isalnum())


def matching_card_fields(db: sqlite3.Connection, reading: CardObservation):
    name = normalize_name(reading.name)
    if not name:
        return
    filters = {
        key: getattr(reading, key) for key in ("league_id", "nation_id", "rare_type", "is_rare")
    }
    for row in db.execute("SELECT data FROM cards WHERE rating = ? ORDER BY id", (reading.rating,)):
        card = json.loads(row["data"])
        # Accepter seulement les noms fournis par le catalogue, sans deviner un nom proche.
        if name not in {normalize_name(n) for n in [card["name"], *card.get("aliases", [])]}:
            continue
        if reading.position and reading.position not in card["positions"]:
            continue
        if any(value is not None and card.get(key) != value for key, value in filters.items()):
            continue
        stats = card.get("stats")
        if reading.stats and (
            not isinstance(stats, dict)
            or any(
                type(stats.get(BASE_STATS[k])) is not int or stats[BASE_STATS[k]] != v
                for k, v in reading.stats.items()
            )
        ):
            continue
        yield card


def find_candidates(db: sqlite3.Connection, reading: CardObservation) -> list[dict]:
    # Même un seul candidat reste à confirmer : le catalogue peut être incomplet.
    return [
        card
        for card in matching_card_fields(db, reading)
        if reading.club_id is None or reading.club_id == card.get("club_id")
    ]


def find_vision_candidates(db, reading):
    exact = find_candidates(db, reading)
    if exact or len(reading.stats) != 6:
        return exact

    # Une lecture approchée du nom ou de la note exige les six statistiques concordantes.
    name = normalize_name(reading.name)
    if len(name) < 3:
        return []
    stats = {BASE_STATS[key]: value for key, value in reading.stats.items()}
    query = " AND ".join("json_extract(data, ?) = ?" for _ in stats)
    parameters = [item for key, value in stats.items() for item in (f"$.stats.{key}", value)]
    candidates = []
    for row in db.execute(f"SELECT data FROM cards WHERE {query} ORDER BY id", parameters):
        card = json.loads(row["data"])
        if reading.position and reading.position not in card["positions"]:
            continue
        aliases = {normalize_name(alias) for alias in (card["name"], *card.get("aliases", []))}
        if card["rating"] != reading.rating:
            ocr, catalogue = str(reading.rating), str(card["rating"])
            if (
                name not in aliases
                or len(ocr) != len(catalogue)
                or not any(a == b for a, b in zip(ocr, catalogue, strict=True))
            ):
                continue
        elif name not in aliases and (
            len(name) < 5
            or not any(
                name in alias
                or SequenceMatcher(None, name, alias).ratio() >= (0.71 if len(name) >= 7 else 0.78)
                for alias in aliases
            )
        ):
            continue
        candidates.append(card)
    return candidates


def dom_candidate_groups(db, reading, rarity):
    exact, different_club = [], []
    complete_fingerprint = (
        reading.club_id
        and reading.league_id
        and reading.nation_id
        and reading.position
        and len(reading.stats) == 6
    )
    for card in matching_card_fields(db, reading):
        if rarity == "Base" and card.get("rare_type") not in (None, 0, 1):
            continue
        if reading.item_score is not None and card.get("item_score") != reading.item_score:
            continue
        if reading.club_id is None or reading.club_id == card.get("club_id"):
            exact.append(card)
        elif complete_fingerprint and card.get("club_id") is not None:
            if "ea_player_id" not in card:
                portrait = db.execute(
                    "SELECT player_id FROM ea_catalogue_players WHERE card_id = ?", (card["id"],)
                ).fetchone()
                if portrait:
                    card["ea_player_id"] = portrait["player_id"]
            different_club.append(card)
    return exact, different_club


def find_dom_candidates(db, reading, rarity):
    exact, different_club = dom_candidate_groups(db, reading, rarity)
    if not different_club:
        return exact
    roster = db.execute(
        "SELECT player_ids FROM ea_club_rosters WHERE club_id = ? AND league_id = ?",
        (reading.club_id, reading.league_id),
    ).fetchone()
    if roster:
        # Le portrait relie le joueur FUTBIN à l'effectif EA du club lu dans la Web App.
        player_ids = set(json.loads(roster["player_ids"]))
        exact.extend(c for c in different_club if c.get("ea_player_id") in player_ids)
    return sorted(exact, key=lambda card: card["id"])


def read_ea_ratings(response):
    response.raise_for_status()
    script = re.search(r'<script[^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>', response.text, re.S)
    if not script:
        raise ValueError("Annuaire EA illisible.")
    page = json.loads(script[1])["props"]["pageProps"]
    if page["gameDetails"]["slug"] != "fc-27":
        raise ValueError("Annuaire EA d'une autre édition.")
    return page


def read_ea_rosters(fetch, clubs):
    page = read_ea_ratings(fetch(1))
    ratings = page["ratingDetails"]
    groups = page["ratingsFilters"]["teamGroups"]
    entries, total = ratings["items"], ratings["totalItems"]
    for number in range(2, 1 + math.ceil(total / 100)):
        entries += read_ea_ratings(fetch(number))["ratingDetails"]["items"]
    if len({(entry["team"]["id"], entry["id"]) for entry in entries}) != total:
        raise ValueError("Annuaire EA incomplet.")
    rosters = {
        (team["id"], int(group["id"])): []
        for group in groups
        for team in group["teams"]
        if team["id"] in clubs
    }
    players = {}
    for entry in entries:
        team, player = entry["team"]["id"], entry["id"]
        if team not in clubs or type(player) is not int or player <= 0:
            raise ValueError("Joueur inattendu dans l'annuaire EA.")
        players.setdefault(team, []).append(player)
    return [
        (team, league, json.dumps(players[team])) for team, league in rosters if team in players
    ]


def refresh_dom_rosters(db, document):
    known = {(r[0], r[1]) for r in db.execute("SELECT club_id, league_id FROM ea_club_rosters")}
    clubs, missing_portraits = set(), {}
    for page in document["pages"]:
        for observation in page["cards"]:
            if observation["loan"]:
                continue
            reading = CardObservation.model_validate(observation["reading"])
            if not reading.club_id:
                continue
            _, alternate = dom_candidate_groups(db, reading, observation.get("rarity"))
            for card in alternate:
                if "ea_player_id" not in card and card["source_url"].startswith(
                    BASE_URL + "/27/player/"
                ):
                    missing_portraits.setdefault(card["id"], set()).add(
                        (reading.club_id, reading.league_id)
                    )
            if (reading.club_id, reading.league_id) not in known and any(
                card.get("ea_player_id") for card in alternate
            ):
                clubs.add(reading.club_id)
    deadline = time.monotonic() + 8
    if missing_portraits:
        # Compléter un ancien cache sans modifier ses cartes, prix ou dates de collecte.
        with httpx.Client(
            base_url=BASE_URL, timeout=3, headers={"User-Agent": "SBC-Vision/0.1 (projet etudiant)"}
        ) as client:
            try:
                editions = Futbin(client).cards(list(missing_portraits)[:60])
            except (httpx.HTTPError, KeyError, TypeError, ValueError):
                editions = []
        with db:
            db.executemany(
                "INSERT OR IGNORE INTO ea_catalogue_players (card_id, player_id) VALUES (?, ?)",
                [(card["id"], card["ea_player_id"]) for card in editions],
            )
        for card in editions:
            if card["ea_player_id"]:
                clubs.update(club for club, _ in missing_portraits[card["id"]] - known)
    if not clubs:
        return
    ids = sorted(clubs)
    batches = [ids[offset : offset + 3] for offset in range(0, len(ids), 3)]
    with httpx.Client(timeout=3) as client, ThreadPoolExecutor(max_workers=3) as workers:

        def fetch_batch(batch):
            def fetch(page):
                if time.monotonic() >= deadline:
                    raise ValueError("Délai de l'annuaire EA dépassé.")
                return client.get(
                    EA_RATINGS_URL, params={"team": ",".join(map(str, batch)), "page": page}
                )

            try:
                return read_ea_rosters(fetch, batch)
            except (httpx.HTTPError, KeyError, TypeError, ValueError):
                return None

        for offset in range(0, len(batches), 3):
            if time.monotonic() >= deadline:
                break
            results = list(workers.map(fetch_batch, batches[offset : offset + 3]))
            with db:
                db.executemany(
                    "INSERT OR REPLACE INTO ea_club_rosters VALUES (?, ?, ?)",
                    (row for result in results if result for row in result),
                )
            # L'annuaire est facultatif : conserver les lots validés si le service répond mal.
            if None in results:
                break


def import_readings(db, source, report, *, pages=2, refresh=False):
    """Enrichir le catalogue depuis l'OCR, sans ajouter de joueurs au club."""
    if pages < 1 or not isinstance(report.get("cards"), list):
        raise ValueError("Fournir un rapport de cartes et un nombre de pages positif.")
    if db.execute(
        "SELECT 1 FROM cards WHERE json_extract(data, '$.source_url') LIKE 'urn:%'"
    ).fetchone():
        raise ValueError(
            "Conserver les données fictives dans une base séparée, sans recherche réelle."
        )
    cards = [{**c, "candidate_ids": [], "needs_confirmation": True} for c in report["cards"]]
    searches, imported = {}, 0
    for card in cards:
        if card.get("issues") or not card.get("reading"):
            continue
        model = CardObservation if report.get("source") == "dom" else CardReading
        reading = model.model_validate(card["reading"])
        if reading.capture_id != report["capture_id"] or reading.element_id != card["element_id"]:
            raise ValueError("La lecture ne correspond pas à sa capture et à son élément.")
        if refresh or not find_candidates(db, reading):
            # Retirer les icônes lues comme ponctuation, sans corriger les lettres du nom.
            name = " ".join("".join(c if c.isalnum() else " " for c in reading.name).split())
            if name not in searches:
                ids = set()
                for number in range(1, pages + 1):
                    found, last = source.page(number, search=name)
                    if found and set(found) <= ids:
                        raise ValueError("FUTBIN répète la même page : recherche arrêtée.")
                    ids.update(found)
                    if number >= last:
                        break
                if ids:
                    # Récupérer aussi les alias manquants des anciennes entrées du cache.
                    imported += import_catalog(db, source, ids=sorted(ids), refresh=True)
                searches[name] = {"name": name, "pages": number, "complete": number >= last}
        card["candidate_ids"] = [c["id"] for c in find_candidates(db, reading)]
    return {
        **report,
        "cards": cards,
        "catalogue_searches": list(searches.values()),
        "imported": imported,
    }


def save_item(db: sqlite3.Connection, item: ClubItem, *, confirmed: bool = False):
    save_items(db, [item], confirmed=confirmed)


def save_items(db: sqlite3.Connection, items: list[ClubItem], *, confirmed: bool = False):
    if confirmed is not True:
        raise ValueError("Confirmer la version et l'exemplaire avant l'ajout au club.")
    if not items or len({item.instance_id for item in items}) != len(items):
        raise ValueError("Le lot doit contenir des identifiants d'exemplaires distincts.")
    now = datetime.now(UTC).isoformat()
    # Une erreur sur le dernier exemplaire annule aussi les premières écritures du lot.
    with db:
        for item in items:
            existing = db.execute(
                "SELECT card_id FROM club_items WHERE instance_id = ?", (item.instance_id,)
            ).fetchone()
            if existing and existing["card_id"] != item.card_id:
                raise ValueError("Cet identifiant d'exemplaire désigne déjà une autre version.")
            if existing:
                # Revoir une carte ne crée pas un doublon et ne retire pas sa protection.
                db.execute(
                    "UPDATE club_items SET source_observation = ?, last_seen_at = ?, "
                    "item_score = COALESCE(?, item_score), protected = MAX(protected, ?) "
                    "WHERE instance_id = ?",
                    (
                        item.source_observation,
                        now,
                        item.item_score,
                        item.protected,
                        item.instance_id,
                    ),
                )
            else:
                db.execute(
                    "INSERT INTO club_items VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        item.instance_id,
                        item.card_id,
                        item.protected,
                        item.tradeable,
                        item.source_observation,
                        now,
                        item.item_score,
                    ),
                )


def _selected_items(db, report, choices):
    """Vérifier les choix avant toute écriture, pour un écran ou plusieurs."""
    if not isinstance(choices, dict):
        raise ValueError("Les choix doivent relier les éléments aux exemplaires.")
    readings = {card["element_id"]: card for card in report["cards"]}
    if len(readings) != len(report["cards"]):
        raise ValueError("Le rapport contient plusieurs lectures du même élément.")
    items = []
    for element_id, choice in choices.items():
        card = readings[element_id]
        reading = CardReading.model_validate(card["reading"])
        if (
            card.get("issues")
            or reading.element_id != element_id
            or reading.capture_id != report["capture_id"]
        ):
            raise ValueError(f"Lecture à corriger avant confirmation : {element_id}.")
        item = ClubItem(
            **choice,
            source_observation=f"{reading.capture_id}:{element_id}",
            item_score=reading.item_score,
        )
        # Recalculer les candidats : une ancienne liste JSON ne prouve pas la correspondance.
        if item.card_id not in {candidate["id"] for candidate in find_candidates(db, reading)}:
            raise ValueError(f"Version incompatible avec la lecture : {element_id}.")
        items.append(item)
    if len({i.instance_id for i in items}) != len(items):
        raise ValueError("Un écran doit contenir des identifiants d'exemplaires distincts.")
    return items


def confirm_readings(db, report, choices, *, confirmed=False):
    """Relier les versions choisies aux exemplaires suivis par le contrôleur."""
    items = _selected_items(db, report, choices)
    save_items(db, items, confirmed=confirmed)
    return len(items)


def sync_scan(db, captures, *, confirmed=False):
    """Fusionner des observations suivies, sans déduire les exemplaires de leur nom."""
    if not isinstance(captures, list) or not captures or type(confirmed) is not bool:
        raise ValueError("Fournir des captures et une confirmation booléenne.")
    known = dict(db.execute("SELECT instance_id, card_id FROM club_items"))
    items, screens, pending = {}, set(), []
    observations = selected = 0
    for capture in captures:
        report, choices = capture["report"], capture["choices"]
        capture_id = report["capture_id"]
        if capture_id in screens:
            raise ValueError("Chaque capture doit avoir un identifiant distinct.")
        screens.add(capture_id)
        observations += len(report["cards"])
        for item in _selected_items(db, report, choices):
            old = items.get(item.instance_id)
            if known.get(item.instance_id, item.card_id) != item.card_id or (
                old and old.card_id != item.card_id
            ):
                raise ValueError("Un même exemplaire désigne plusieurs versions.")
            if old:
                for field in ("tradeable", "item_score"):
                    before, after = getattr(old, field), getattr(item, field)
                    if before is not None and after is not None and before != after:
                        raise ValueError(f"Observations contradictoires : {field}.")
                # Une nouvelle vue conserve la protection et les informations déjà connues.
                item = item.model_copy(
                    update={
                        "protected": old.protected or item.protected,
                        "tradeable": old.tradeable if item.tradeable is None else item.tradeable,
                        "item_score": item.item_score or old.item_score,
                    }
                )
            items[item.instance_id] = item
            selected += 1
        pending.extend(
            {"capture_id": capture_id, "element_id": card["element_id"]}
            for card in report["cards"]
            if card["element_id"] not in choices
        )
    # Tout le lot est vérifié avant d'enregistrer une seule transaction.
    if confirmed and items:
        save_items(db, list(items.values()), confirmed=True)
    return {
        "captures": len(screens),
        "observations": observations,
        "selected": selected,
        "items": len(items),
        "reobserved": selected - len(items),
        "new": len(items.keys() - known.keys()),
        "saved": len(items) if confirmed else 0,
        "pending": pending,
    }


def save_dom_scan(db, document, *, confirmed=False):
    """Conserver les observations HTML et, après confirmation, leur comptage local."""
    pages = document["pages"]
    complete = document["complete"]
    active_policy = document.get("protection_policy") == "active_squad"
    if pages[0]["has_previous"] or (complete and pages[-1]["has_next"]):
        raise ValueError("Le scan doit partir de la première page et atteindre la dernière.")
    if any(not p["has_next"] for p in pages[:-1]) or any(not p["has_previous"] for p in pages[1:]):
        raise ValueError("Pagination incohérente.")
    cards, signatures, ids, ocr_matched = [], set(), set(), 0
    for page in pages:
        signature = json.dumps(
            [{**c["reading"], "element_id": "", "capture_id": ""} for c in page["cards"]],
            sort_keys=True,
        )
        if signature in signatures:
            raise ValueError("Page répétée : le scan n'est pas complet.")
        signatures.add(signature)
        for card in page["cards"]:
            if active_policy and type(card.get("active")) is not bool:
                raise ValueError("Relancer le scan pour lire l'appartenance à l'équipe active.")
            reading = CardObservation.model_validate(card["reading"])
            if reading.capture_id != document["capture_id"] or reading.element_id in ids:
                raise ValueError("Identifiant d'observation incohérent ou répété.")
            ids.add(reading.element_id)
            candidates = find_dom_candidates(db, reading, card.get("rarity"))
            cards.append({**card, "candidate_ids": [c["id"] for c in candidates]})
        # Concordance nom/note sur cette page, distincte d'un benchmark OCR indépendant.
        remaining = [c["reading"] for c in page["cards"] if c["visible"]]
        for result in (page.get("ocr") or {}).get("cards", []):
            observed = result["reading"]
            if observed and not result["issues"]:
                match = next(
                    (
                        c
                        for c in remaining
                        if c["rating"] == observed["rating"]
                        and normalize_name(c["name"]) == normalize_name(observed["name"])
                    ),
                    None,
                )
                if match is not None:
                    ocr_matched += 1
                    remaining.remove(match)
    usable = [c for c in cards if not c["loan"] and len(c["candidate_ids"]) == 1]
    if confirmed and (not complete or not usable):
        raise ValueError("Un scan complet et des versions identifiées sont nécessaires.")
    if (
        confirmed
        and db.execute(
            "SELECT 1 FROM club_items WHERE instance_id NOT LIKE 'dom:%' "
            "AND instance_id NOT LIKE 'vision:%' LIMIT 1"
        ).fetchone()
    ):
        raise ValueError("L'inventaire contient des copies manuelles : rapprochement nécessaire.")
    counts, items = Counter(), []
    known = list_items(db)
    previous = {item["card_id"]: item for item in known}
    previous_counts = Counter(item["card_id"] for item in known)
    new_counts = Counter(card["candidate_ids"][0] for card in usable)
    protected_versions = {item["card_id"] for item in known if item["protected"]}
    for card in usable:
        version = card["candidate_ids"][0]
        counts[version] += 1
        # Ordinal local par version, jamais présenté comme un identifiant d'exemplaire EA.
        items.append(
            ClubItem(
                instance_id=f"dom:{version}:{counts[version]}",
                card_id=version,
                # L'accueil protège l'équipe active ; les anciens imports gardent leur politique.
                protected=(
                    version in protected_versions
                    or any(c.get("active") and version in c["candidate_ids"] for c in cards)
                )
                if active_policy
                else previous[version]["protected"]
                if previous_counts[version] == new_counts[version] == 1
                else True,
                source_observation=f"dom:{document['capture_id']}:{card['reading']['element_id']}",
            )
        )
    report = {
        "capture_id": document["capture_id"],
        "source": "dom",
        "complete": complete,
        "pages": len(pages),
        "observed": len(cards),
        "identified": len(usable),
        "protected": sum(item.protected for item in items),
        "protection_policy": "active_squad" if active_policy else "preserve",
        "active_squad": sum(c.get("active") is True for c in cards),
        "categories": dict(Counter(card_category(c) for c in cards)),
        "loans": sum(c["loan"] for c in cards),
        "pending": len(cards) - len(usable),
        "ocr_readable": sum(
            bool(c["reading"]) and not c["issues"]
            for p in pages
            if p.get("ocr")
            for c in p["ocr"]["cards"]
        ),
        "inventory_updated": confirmed,
        "ocr_matched": ocr_matched,
        "cards": cards,
    }
    with db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS club_scans (id TEXT PRIMARY KEY, data TEXT NOT NULL)"
        )
        db.execute(
            "INSERT OR REPLACE INTO club_scans VALUES (?, ?)",
            (
                document["capture_id"],
                json.dumps({"observation": document, "report": report}),
            ),
        )
        if confirmed:
            save_inventory_snapshot(db, {"observation": document, "report": report})
            db.execute(
                "DELETE FROM club_items WHERE instance_id LIKE 'dom:%' "
                "OR instance_id LIKE 'vision:%'"
            )
            save_items(db, items, confirmed=True)
        elif db.execute("SELECT 1 FROM sqlite_master WHERE name='inventory_state'").fetchone():
            previous_state = db.execute("SELECT data FROM inventory_state WHERE id=1").fetchone()
            if previous_state:
                state = json.loads(previous_state[0])
                state["placement_pending"] = document["capture_id"]
                save_inventory_snapshot(db, state)
    return report


def save_inventory_snapshot(db, document):
    """Le dernier inventaire confirmé reste distinct des relevés encore à vérifier."""
    db.execute(
        "CREATE TABLE IF NOT EXISTS inventory_state (id INTEGER PRIMARY KEY, data TEXT NOT NULL)"
    )
    db.execute("INSERT OR REPLACE INTO inventory_state VALUES (1, ?)", (json.dumps(document),))


def card_category(card):
    """Le type vient du libellé de rareté affiché, jamais d'une couleur devinée."""
    if card["loan"]:
        return "prêts"
    label = card.get("rarity") or "Type non lu"
    key = normalize_name(label)
    if key in {"base", "or", "argent", "bronze"}:
        return (
            "or"
            if card["reading"]["rating"] >= 75
            else "argent"
            if card["reading"]["rating"] >= 65
            else "bronze"
        )
    if "teamoftheweek" in key or "totw" in key:
        return "TOTW"
    if "icon" in key:
        return "Icônes"
    if "hero" in key:
        return "Héros"
    return label


def set_protected(db: sqlite3.Connection, instance_id: str, protected: bool):
    if type(protected) is not bool:
        raise ValueError("La protection doit être un booléen.")
    with db:
        result = db.execute(
            "UPDATE club_items SET protected = ? WHERE instance_id = ?", (protected, instance_id)
        )
        if result.rowcount == 0:
            raise ValueError("Exemplaire introuvable dans le club.")


def list_items(db: sqlite3.Connection, *, unprotected_only: bool = False) -> list[dict]:
    rows = db.execute(
        """SELECT i.*, c.name, c.rating FROM club_items i JOIN cards c ON c.id = i.card_id
           WHERE (? = 0 OR i.protected = 0) ORDER BY i.card_id, i.instance_id""",
        (unprotected_only,),
    )
    items = [dict(row) for row in rows]
    for item in items:
        item["protected"] = bool(item["protected"])
        if item["tradeable"] is not None:
            item["tradeable"] = bool(item["tradeable"])
    return items


def load_pool(
    db, market, *, now=None, max_age_hours=24, keep_owned_estimates=False
) -> list[Candidate]:
    now = now or datetime.now(UTC)
    if market not in ("ps", "pc") or max_age_hours <= 0:
        raise ValueError("Choisir une série ps/pc et une durée de validité positive.")
    cards = {row["id"]: json.loads(row["data"]) for row in db.execute("SELECT id, data FROM cards")}
    pool = []

    def add(card, key, owned, protected=False, score=None):
        observed = datetime.fromisoformat(card["observed_at"])
        if observed.tzinfo is None:
            raise ValueError("La date de collecte doit inclure son fuseau horaire.")
        value = card["prices"].get(market)
        # Une ancienne estimation du club ne constitue pas un prix d'achat.
        if observed > now or (
            observed < now - timedelta(hours=max_age_hours) and not (owned and keep_owned_estimates)
        ):
            value = None
        if type(value) is not int or value <= 0:
            value = None
        pool.append(
            Candidate(
                key=key,
                card_id=card["id"],
                base_id=card["base_id"],
                name=card["name"],
                rating=card["rating"],
                positions=card["positions"],
                nation_id=card["nation_id"],
                league_id=card["league_id"],
                club_id=card.get("club_id"),
                card_level=card.get("card_level"),
                item_score=score if score is not None else card.get("item_score"),
                chemistry_kind=card.get("chemistry_kind", "unsupported"),
                max_quantity=1 if owned else card.get("market_quantity", 1),
                is_rare=card["is_rare"],
                is_totw=card.get("is_totw"),
                owned=owned,
                protected=protected,
                value=value,
                source_url=card["source_url"],
                observed_at=card["observed_at"],
            )
        )

    for item in list_items(db):
        add(
            cards[item["card_id"]],
            f"club:{item['instance_id']}",
            True,
            item["protected"],
            item["item_score"],
        )
    for card in cards.values():
        # Un statut non échangeable dans le catalogue n'est pas une offre d'achat.
        if not card.get("untradeable", False):
            add(card, f"market:{card['id']}", False)
    return pool


def seed_demo(db, club, extra_cards):
    if any(
        not json.loads(row["data"])["source_url"].startswith("urn:sbc-vision:synthetic:")
        for row in db.execute("SELECT data FROM cards")
    ):
        raise ValueError("La démo nécessite une base sans données réelles.")
    save_cards(db, club["catalogue"] + extra_cards)
    for item in club["items"]:
        save_item(db, ClubItem.model_validate(item), confirmed=True)
