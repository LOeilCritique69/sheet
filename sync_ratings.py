import json
import os
import re
import unicodedata
from bs4 import BeautifulSoup
from google.oauth2 import service_account
from googleapiclient.discovery import build
from playwright.sync_api import sync_playwright

LETTERBOXD_USER = os.environ.get("LETTERBOXD_USER", "oni_le_chan")
SPREADSHEET_ID = os.environ.get("SPREADSHEET_ID", "").strip()
SHEET_NAME = os.environ.get("SHEET_NAME", "LISTES").strip()
GCP_SA_JSON = os.environ.get("GCP_SA_JSON", "").strip()

DATA_START_ROW = 3
NOTE_COL_LETTER = "D"  # Colonne D = NOTE de FILMS — VUS

BILINGUAL_ALIASES = {
    "les evades": "the shawshank redemption",
    "un jour sans fin": "groundhog day",
    "la demoiselle et le dragon": "damsel",
    "la plateforme": "the platform",
    "le comte de monte cristo": "the count of monte cristo",
    "malefique": "maleficent",
    "4 fantastiques 2025": "the fantastic four first steps",
    "superman james gunn": "superman",
    "supergirl ancien": "supergirl",
    "a la recherche du bonheur": "the pursuit of happyness",
    "evasion": "escape plan",
    "dragon rouge": "red dragon",
    "l age de glace": "ice age",
    "la cite de dieu": "city of god",
    "la liste de schindler": "schindlers list",
    "le bon la brute et le truand": "the good the bad and the ugly",
    "time out": "in time",
    "le pianiste": "the pianist",
    "les affranchis": "goodfellas",
    "les affranchi": "goodfellas",
    "rencontre avec joe black": "meet joe black",
    "volte face": "face off",
    "le voyage de chihiro": "spirited away",
    "le tombeau des lucioles": "grave of the fireflies",
    "le labyrinthe de pan": "pans labyrinth",
    "la forme de l eau": "the shape of water",
    "les trois mousquetaires": "the three musketeers d artagnan",
    "pirates des caraibes": "pirates of the caribbean the curse of the black pearl",
    "la planete des singes": "rise of the planet of the apes",
    "vice versa": "inside out",
    "zootopie": "zootopia",
    "zootopie 2": "zootopia 2",
    "vaiana": "moana",
    "28 jours plus tard": "28 days later",
    "28 semaines plus tard": "28 weeks later",
    "a contre sens": "my fault",
    "annebelle": "annabelle",
    "django 66": "django",
    "equalizers": "the equalizer",
    "hansel gretel": "hansel gretel witch hunters",
    "incassable": "unbreakable",
    "insaisissable": "now you see me",
    "l apprenti sorcier": "the sorcerer s apprentice",
    "la tour montparnasse infernale": "don t die too hard",
    "les profs": "serial teachers",
    "matrix": "the matrix",
    "mayday": "plane",
    "night call": "nightcrawler",
    "old boy": "oldboy",
    "prisonners": "prisoners",
    "robot sauvage": "the wild robot",
    "spider man miles": "spider man into the spider verse",
    "spider man tom": "spider man homecoming",
    "spider man tobey": "spider man",
    "tenet pas fini": "tenet",
    "x men dark phoenix": "dark phoenix",
    "x men 2": "x2",
    "moana live action": "moana",
}


def normaliser_texte(texte: str) -> str:
    if not texte:
        return ""
    s = unicodedata.normalize("NFD", str(texte))
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    s = re.sub(r"[❌✔️✅✓✗✘✔\u2713\u2714\u2705\u2611\ufe0f⏳🎬📺✨🎮📚]", "", s)
    s = re.sub(r"[^a-zA-Z0-9\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip().lower()


def generer_cles_recherche(raw_title: str, year: str = "") -> list[str]:
    keys = []
    base = normaliser_texte(raw_title)
    if not base:
        return keys

    keys.append(base)
    if year:
        keys.append(f"{base} {year.strip()}")

    if base in BILINGUAL_ALIASES:
        alias = BILINGUAL_ALIASES[base]
        keys.append(alias)
        if year:
            keys.append(f"{alias} {year.strip()}")

    for fr, en in BILINGUAL_ALIASES.items():
        if en == base:
            keys.append(fr)

    without_parens = normaliser_texte(re.sub(r"\([^)]*\)", " ", str(raw_title)))
    if without_parens and not re.search(
        r"\b(19\d\d|20\d\d|66|ancien|live action)\b", str(raw_title), re.I
    ):
        keys.append(without_parens)
        if without_parens in BILINGUAL_ALIASES:
            keys.append(BILINGUAL_ALIASES[without_parens])

    return list(dict.fromkeys(keys))


def extraire_note_10(container) -> int | None:
    for el in container.find_all(["span", "p", "div"]):
        classes = el.get("class", [])
        for cls in classes:
            m = re.match(r"^rated-(\d{1,2})$", cls)
            if m:
                val = int(m.group(1))
                if 1 <= val <= 10:
                    return val

    rating_span = container.find("span", class_=re.compile(r"\brating\b"))
    if rating_span:
        txt = rating_span.get_text(" ", strip=True)
        full_stars = txt.count("★")
        half_star = 1 if "½" in txt else 0
        total = full_stars * 2 + half_star
        if 1 <= total <= 10:
            return total

    return None


def extraire_titre_et_annee(container) -> tuple[str, str]:
    for attr in ("data-film-name", "data-item-name", "data-item-full-display-name"):
        if container.has_attr(attr) and container[attr].strip():
            raw = container[attr].strip()
            m = re.search(r"\((\d{4})\)\s*$", raw)
            if m:
                return re.sub(r"\s*\(\d{4}\)\s*$", "", raw).strip(), m.group(1)
            return raw, ""

    child_with_attr = container.find(
        attrs={"data-film-name": True}
    ) or container.find(attrs={"data-item-name": True})
    if child_with_attr:
        raw = (
            child_with_attr.get("data-film-name")
            or child_with_attr.get("data-item-name")
            or ""
        ).strip()
        if raw:
            m = re.search(r"\((\d{4})\)\s*$", raw)
            if m:
                return re.sub(r"\s*\(\d{4}\)\s*$", "", raw).strip(), m.group(1)
            return raw, ""

    img = container.find("img")
    if img and img.get("alt"):
        raw = img.get("alt").strip()
        m = re.search(r"\((\d{4})\)\s*$", raw)
        if m:
            return re.sub(r"\s*\(\d{4}\)\s*$", "", raw).strip(), m.group(1)
        return raw, ""

    return "", ""


def recuperer_html_letterboxd(url: str) -> str:
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled"],
        )
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            locale="en-US",
            viewport={"width": 1366, "height": 900},
        )
        context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
        )
        page = context.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=35000)
        try:
            page.wait_for_selector("li.poster-container, li.griditem, div.poster", timeout=10000)
        except Exception:
            pass
        page.wait_for_timeout(3000)
        html = page.content()
        browser.close()
        return html


def recuperer_notes_letterboxd(username: str) -> dict[str, int]:
    url = f"https://letterboxd.com/{username}/films/ratings/by/rated-date/"
    html = recuperer_html_letterboxd(url)
    soup = BeautifulSoup(html, "html.parser")
    ratings_by_key: dict[str, int] = {}

    items = soup.select(
        "ul.poster-list li, ul.grid li, li.poster-container, li.griditem, div.poster"
    )
    for item in items:
        raw_title, year = extraire_titre_et_annee(item)
        if not raw_title:
            continue

        note10 = extraire_note_10(item)
        if note10 is None:
            continue

        for key in generer_cles_recherche(raw_title, year):
            if key not in ratings_by_key:
                ratings_by_key[key] = note10

    if not ratings_by_key:
        page_title = soup.title.string.strip() if soup.title and soup.title.string else "sans titre"
        print(f"Debug : titre page = '{page_title}', éléments détectés = {len(items)}")

    return ratings_by_key


def get_sheets_service():
    if not GCP_SA_JSON:
        raise RuntimeError("Variable d'environnement GCP_SA_JSON manquante.")
    info = json.loads(GCP_SA_JSON)
    creds = service_account.Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/spreadsheets"]
    )
    return build("sheets", "v4", credentials=creds)


def main():
    if not SPREADSHEET_ID:
        raise RuntimeError("Variable d'environnement SPREADSHEET_ID manquante.")

    lb_ratings = recuperer_notes_letterboxd(LETTERBOXD_USER)
    print(f"Notes récupérées sur Letterboxd : {len(lb_ratings)} clés indexées.")
    if not lb_ratings:
        print("Aucune note extraite depuis la page Letterboxd.")
        return

    service = get_sheets_service()
    sheet_api = service.spreadsheets()

    read_range = f"{SHEET_NAME}!C{DATA_START_ROW}:D"
    resp = sheet_api.values().get(spreadsheetId=SPREADSHEET_ID, range=read_range).execute()
    rows = resp.get("values", [])

    updates = []
    for idx, row in enumerate(rows):
        row_num = DATA_START_ROW + idx
        title = row[0] if len(row) > 0 else ""
        current_note = row[1] if len(row) > 1 else ""
        if not title:
            continue

        keys = generer_cles_recherche(title)
        new_note = next((lb_ratings[k] for k in keys if k in lb_ratings), None)
        if new_note is None:
            continue

        if str(current_note).strip() != str(new_note):
            updates.append({
                "range": f"{SHEET_NAME}!{NOTE_COL_LETTER}{row_num}",
                "values": [[new_note]],
            })
            print(f"Ligne {row_num} ({title}) : {current_note or 'vide'} -> {new_note}")

    if not updates:
        print("Aucune modification de note détectée.")
        return

    sheet_api.values().batchUpdate(
        spreadsheetId=SPREADSHEET_ID,
        body={"valueInputOption": "USER_ENTERED", "data": updates},
    ).execute()
    print(f"{len(updates)} note(s) mise(s) à jour dans {SHEET_NAME}.")


if __name__ == "__main__":
    main()
