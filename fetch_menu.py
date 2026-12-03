"""
Fetches the current menu data for predskolska.rs, parses it, and writes JSON
artifacts that the front-end (index.html) can consume.

By default the script targets the configured month/year, discovers the monthly
menu PDF from the monthly page, and lets you override source URLs via CLI flags.
"""

from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import pathlib
import re
import subprocess
import urllib.parse
from typing import Dict, Iterable, List, Optional

import pdfplumber
import requests
from bs4 import BeautifulSoup
from notify_menu import send_notification

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)

# WordPress uses latin, lower-case month slugs in URLs.
MONTH_SLUGS = {
    1: "januar",
    2: "februar",
    3: "mart",
    4: "april",
    5: "maj",
    6: "jun",
    7: "jul",
    8: "avgust",
    9: "septembar",
    10: "oktobar",
    11: "novembar",
    12: "decembar",
}

DATE_RE = re.compile(r"(\d{1,2})\s*[.,]\s*(\d{1,2})\s*[.,]\s*(\d{4})")
DEFAULT_INGREDIENTS_PDF_URL = (
    "https://predskolska.rs/wp-content/uploads/2024/12/"
    "%D0%A1%D0%90%D0%A1%D0%A2%D0%90%D0%92-%D0%9D%D0%90%D0%9C%D0%98%D0%A0"
    "%D0%9D%D0%98%D0%A6%D0%90-%D0%A3-%D0%88%D0%95%D0%9B%D0%98%D0%9C%D0%90-"
    "13.12.2024.pdf"
)


def serbian_month_slug(month: int) -> str:
    if month not in MONTH_SLUGS:
        raise ValueError(f"Nepoznat mesec: {month}")
    return MONTH_SLUGS[month]


def month_page_url(year: int, month: int) -> str:
    return f"https://www.predskolska.rs/jelovnik-{serbian_month_slug(month)}-{year}/"


def fetch_bytes(url: str) -> bytes:
    resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=30)
    resp.raise_for_status()
    return resp.content


def fetch_html(url: str) -> str:
    return fetch_bytes(url).decode("utf-8", errors="ignore")


def clean_spaces(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def parse_source_updated_at(html: str) -> Optional[str]:
    tag = BeautifulSoup(html, "html.parser").find("meta", property="og:updated_time")
    return tag.get("content") or None if tag else None


def parse_date_match(match: re.Match[str]) -> str:
    day, month, year = (int(part) for part in match.groups())
    return dt.date(year, month, day).isoformat()


def normalize_for_match(text: str) -> str:
    normalized = text.lower()
    replacements = {
        "č": "c",
        "ć": "c",
        "š": "s",
        "đ": "dj",
        "ž": "z",
        "љ": "lj",
        "њ": "nj",
        "č": "c",
    }
    for src, target in replacements.items():
        normalized = normalized.replace(src, target)
    return normalized


def detect_meal_from_line(line: str) -> Optional[Dict[str, str]]:
    """
    Returns a meal dict with code/title/description if the line describes a meal.
    """
    lowered = line.lower()
    patterns = [
        ("d", ["dorucak", "doru\u010dak", "\u0434\u043e\u0440\u0443\u0447\u0430\u043a"]),
        ("u", ["uzina", "u\u017eina", "\u0443\u0436\u0438\u043d\u0430"]),
        ("r", ["rucak", "ru\u010dak", "\u0440\u0443\u0447\u0430\u043a"]),
    ]
    for code, keys in patterns:
        for key in keys:
            if lowered.startswith(key):
                parts = re.split(r"[–\-:]", line, maxsplit=1)
                desc = parts[1].strip() if len(parts) > 1 else ""
                return {"code": code, "title": parts[0].strip(), "description": desc}
    return None


def parse_menu_changes(html: str) -> Dict:
    soup = BeautifulSoup(html, "html.parser")
    container = soup.select_one("article .entry-content") or soup
    section_heading = re.compile(
        r"^(?:јеловник\s+за\s+вртић|jelovnik\s+za\s+vrti[cć])",
        re.IGNORECASE,
    )
    target_unit = re.compile(r"крцко\s+орашчић|krcko\s+orascic", re.IGNORECASE)
    lines = []
    heading_blocks = set()
    for node in container.find_all(string=True):
        line = clean_spaces(str(node))
        if not line:
            continue
        # A heading's kindergarten name may be in a separate bold/span node.
        block = node.find_parent(["p", "h1", "h2", "h3", "h4", "h5", "h6"])
        block_text = clean_spaces(block.get_text(" ", strip=True)) if block else line
        if section_heading.match(block_text):
            block_id = id(block) if block else id(node)
            if block_id not in heading_blocks:
                lines.append(block_text)
                heading_blocks.add(block_id)
        else:
            lines.append(line)

    entries: List[Dict] = []
    current_day: Optional[Dict] = None
    last_meal: Optional[Dict] = None
    include_section = True

    for line in lines:
        if section_heading.match(line):
            include_section = bool(target_unit.search(normalize_for_match(line)))
            current_day = None
            last_meal = None
            continue

        if line.upper().startswith("IZMENA JELOVNIKA") or line.startswith("ИЗМЕНА"):
            include_section = True
            current_day = None
            last_meal = None
            continue

        if not include_section:
            continue

        date_match = DATE_RE.search(line)
        if date_match:
            iso_date = parse_date_match(date_match)
            weekday = line[date_match.end() :].strip(" .")
            current_day = {"date": iso_date, "weekday": weekday, "meals": [], "raw": []}
            entries.append(current_day)
            last_meal = None
            continue

        if not current_day:
            continue

        meal_info = detect_meal_from_line(line)
        if meal_info:
            meal_entry = {
                "code": meal_info["code"],
                "title": meal_info["title"],
                "text": meal_info["description"],
                "affected_units": [],
                "notes": [],
                "raw": line,
            }
            current_day["meals"].append(meal_entry)
            last_meal = meal_entry
            continue

        if last_meal:
            if "," in line:
                units = [clean_spaces(part).strip(".") for part in line.split(",") if part.strip()]
                last_meal["affected_units"].extend(units)
            last_meal["notes"].append(line)
        else:
            current_day["raw"].append(line)

    inherit_group_units(entries)
    return {"entries": entries}


def inherit_group_units(entries: List[Dict]) -> None:
    """Carry a group's unit list to later meals, stopping at each date heading."""
    for entry in entries:
        group_units = []
        for meal in entry.get("meals", []):
            if meal.get("affected_units"):
                group_units = meal["affected_units"]
            elif group_units:
                meal["affected_units"] = list(group_units)


def find_pdf_urls_after_marker(
    html: str, page_url: str, keywords: Iterable[str], max_links: int = 3
) -> List[str]:
    soup = BeautifulSoup(html, "html.parser")
    container = soup.select_one("article .entry-content") or soup

    def is_pdf(href: str) -> bool:
        return ".pdf" in href.lower()

    def resolve(href: str) -> str:
        return urllib.parse.urljoin(page_url, href)

    normalized_keywords = [normalize_for_match(k) for k in keywords]
    lowered_keywords = [k.lower() for k in keywords]

    marker = None
    for tag in container.find_all(["h1", "h2", "h3", "h4", "p", "strong", "b", "span", "div"]):
        text = clean_spaces(tag.get_text(" ", strip=True))
        if not text:
            continue
        normalized = normalize_for_match(text)
        lowered = text.lower()
        if any(k in normalized for k in normalized_keywords) or any(k in lowered for k in lowered_keywords):
            marker = tag
            break

    pdf_links: List[str] = []
    if marker:
        for link in marker.find_all_next("a", href=True):
            href = link["href"].strip()
            if href and is_pdf(href):
                pdf_links.append(resolve(href))
                if len(pdf_links) >= max_links:
                    break
        if pdf_links:
            return pdf_links

    pdf_links = []
    for link in container.find_all("a", href=True):
        href = link["href"].strip()
        if href and is_pdf(href):
            pdf_links.append((href, link.get_text(" ", strip=True)))

    for href, text in pdf_links:
        text_norm = normalize_for_match(text)
        href_norm = normalize_for_match(urllib.parse.unquote(href))
        if any(k in text_norm for k in normalized_keywords) or any(
            k in href_norm for k in normalized_keywords
        ):
            return [resolve(href)]

    if pdf_links:
        return [resolve(pdf_links[0][0])]

    return []


def find_pdf_url_by_keywords(html: str, page_url: str, keywords: Iterable[str]) -> Optional[str]:
    soup = BeautifulSoup(html, "html.parser")
    container = soup.select_one("article .entry-content") or soup
    normalized_keywords = [normalize_for_match(k) for k in keywords]
    lowered_keywords = [k.lower() for k in keywords]

    for link in container.find_all("a", href=True):
        href = link["href"].strip()
        if not href or ".pdf" not in href.lower():
            continue

        text = clean_spaces(link.get_text(" ", strip=True))
        decoded_href = urllib.parse.unquote(href)
        normalized_text = normalize_for_match(text)
        normalized_href = normalize_for_match(decoded_href)
        lowered_text = text.lower()
        lowered_href = decoded_href.lower()

        if (
            any(k in normalized_text or k in normalized_href for k in normalized_keywords)
            or any(k in lowered_text or k in lowered_href for k in lowered_keywords)
        ):
            return urllib.parse.urljoin(page_url, href)

    return None


def find_monthly_menu_pdf_url(html: str, page_url: str) -> Optional[str]:
    links = find_pdf_urls_after_marker(
        html,
        page_url,
        ["izmena jelovnika", "jelovnik", "измена јеловника"],
    )
    return links[0] if links else None


def extract_pdf_lines(pdf_bytes: bytes) -> List[str]:
    lines: List[str] = []
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        for page in pdf.pages:
            text = page.extract_text() or ""
            for raw in text.splitlines():
                line = clean_spaces(raw)
                if line:
                    lines.append(line)
    return lines


def map_meal_code(ch: str) -> Optional[str]:
    first = ch.lower()
    if first in {"d", "\u0434"}:
        return "d"
    if first in {"u", "\u0443"}:
        return "u"
    if first in {"r", "\u0440"}:
        return "r"
    return None


def strip_calories(text: str) -> (str, List[float]):
    calorie_pattern = re.compile(
        r"(?:[-–]?\s*)?((?:\d+[.,]?\d*)\s*(?:kcal|kal)(?:\s*/\s*\d+[.,]?\d*\s*(?:kcal|kal))*)",
        flags=re.IGNORECASE,
    )
    calories: List[float] = []
    match = calorie_pattern.search(text)
    cleaned = text
    if match:
        numbers = re.findall(r"\d+[.,]?\d*", match.group(1))
        calories = [float(num.replace(",", ".")) for num in numbers]
        cleaned = (text[: match.start()] + text[match.end() :]).strip(" -/;:,")
    return cleaned, calories


def clean_pdf_meal_text(text: str) -> str:
    t = clean_spaces(text)
    # Remove known boilerplate / contact info
    contact_patterns = [
        r"kontakt telefoni centralne kuhinje.*",
        r"контакт телефони централне кухиње.*",
    ]
    for pat in contact_patterns:
        t = re.sub(pat, "", t, flags=re.IGNORECASE)
    # Strip trailing meal labels
    tail_patterns = [
        r"(doručak|dorucak|доручак)$",
        r"(užina|uzina|ужина)$",
        r"(ručak|rucak|ручак)$",
    ]
    for pat in tail_patterns:
        t = re.sub(rf"[\s,.\-–]*{pat}", "", t, flags=re.IGNORECASE)
    return t.strip(" ,.-–")


def parse_monthly_menu(pdf_bytes: bytes) -> Dict:
    lines = extract_pdf_lines(pdf_bytes)
    days: List[Dict] = []
    current: Optional[Dict] = None
    last_meal: Optional[Dict] = None

    for line in lines:
        if re.search(r"kontakt telefoni centralne kuhinje", line, re.IGNORECASE) or re.search(
            r"контакт телефони централне кухиње", line, re.IGNORECASE
        ):
            continue

        date_match = DATE_RE.search(line)
        if date_match and (not line.strip().startswith(("-", "Д-", "У-", "Р-", "D-", "U-", "R-"))):
            if current:
                days.append(current)
            iso_date = parse_date_match(date_match)
            weekday = line[date_match.end() :].strip(" .")
            current = {"date": iso_date, "weekday": weekday, "meals": []}
            last_meal = None
            continue

        if not current:
            continue

        meal_match = re.match(r"^([A-Za-z\u0410-\u042f\u0430-\u044f])[-–]\s*(.+)", line)
        if meal_match:
            code = map_meal_code(meal_match.group(1))
            if not code:
                continue
            text_body = meal_match.group(2).strip()
            description, calories = strip_calories(text_body)
            description = clean_pdf_meal_text(description)
            meal_entry = {
                "code": code,
                "text": description,
                "calories": calories,
                "raw": line,
            }
            current["meals"].append(meal_entry)
            last_meal = meal_entry
            continue

        if last_meal:
            last_meal["text"] = clean_pdf_meal_text(f"{last_meal['text']} {line}".strip())

    if current:
        days.append(current)

    return {"days": days}


def parse_ingredients(pdf_bytes: bytes) -> Dict:
    lines = extract_pdf_lines(pdf_bytes)
    items: List[Dict] = []
    current_item: Optional[Dict] = None
    current_category = ""

    for line in lines:
        if line.isupper() and ":" not in line and len(line) < 40:
            current_category = line
            continue

        if ":" in line:
            name_part, ingredients_part = line.split(":", 1)
            if current_item:
                items.append(current_item)
            current_item = {
                "name": clean_spaces(name_part),
                "ingredients_raw": ingredients_part.strip(),
                "ingredients": [],
                "category": current_category,
            }
        elif current_item:
            current_item["ingredients_raw"] = f"{current_item['ingredients_raw']} {line}".strip()

    if current_item:
        items.append(current_item)

    for item in items:
        raw = item["ingredients_raw"]
        split_ingredients = [clean_spaces(p) for p in re.split(r",|;", raw) if clean_spaces(p)]
        item["ingredients"] = split_ingredients

    return {"items": items}


def parse_allergens(pdf_bytes: bytes) -> Dict:
    def normalize_cell(value: Optional[str]) -> str:
        return clean_spaces(value or "")

    def is_header_row(row: List[str]) -> bool:
        joined = " ".join(cell for cell in row if cell)
        return "namirnica" in normalize_for_match(joined)

    def parse_table_row(row: List[str], header: List[str]) -> Optional[Dict]:
        cells = [normalize_cell(cell) for cell in row]
        if not any(cells):
            return None
        name = cells[0]
        flags = []
        for cell in cells[1 : len(header)]:
            flags.append("*" in cell)
        return {"name": name, "flags": flags}

    def extract_tables(page: pdfplumber.page.Page) -> List[List[List[str]]]:
        settings = {
            "vertical_strategy": "lines",
            "horizontal_strategy": "lines",
            "intersection_tolerance": 5,
            "snap_tolerance": 3,
            "join_tolerance": 3,
            "edge_min_length": 3,
            "min_words_vertical": 1,
            "min_words_horizontal": 1,
        }
        try:
            tables = page.extract_tables(table_settings=settings) or []
        except TypeError:
            try:
                tables = page.extract_tables(settings=settings) or []
            except TypeError:
                tables = page.extract_tables() or []
        if tables:
            return tables
        return page.extract_tables() or []

    def parse_by_positions(
        page: pdfplumber.page.Page, header: Optional[List[str]]
    ) -> (Optional[List[str]], List[Dict]):
        words = page.extract_words(extra_attrs=["x0", "x1", "top", "bottom"])
        if not words:
            return header, []

        words.sort(key=lambda w: (w["top"], w["x0"]))
        lines: List[List[Dict]] = []
        current: List[Dict] = []
        current_top: Optional[float] = None
        for word in words:
            if current_top is None or abs(word["top"] - current_top) <= 3:
                current.append(word)
                current_top = word["top"] if current_top is None else current_top
            else:
                lines.append(current)
                current = [word]
                current_top = word["top"]
        if current:
            lines.append(current)

        header_idx = None
        for idx, line in enumerate(lines):
            text = clean_spaces(" ".join(w["text"] for w in line))
            if "namirnica" in normalize_for_match(text):
                header_idx = idx
                break

        if header_idx is None:
            return header, []

        header_lines: List[List[Dict]] = []
        for line in lines[header_idx : header_idx + 5]:
            text = clean_spaces(" ".join(w["text"] for w in line))
            if "*" in text:
                break
            header_lines.append(line)

        header_words = [w for line in header_lines for w in line]
        filtered = []
        ignore_words = {
            "namirnica",
            "alergen",
            "alergeni",
            "info",
            "sadrze",
            "koje",
        }
        for w in header_words:
            token = normalize_for_match(w["text"])
            if token in ignore_words:
                continue
            filtered.append(w)

        filtered.sort(key=lambda w: w["x0"])
        clusters: List[List[Dict]] = []
        for word in filtered:
            if not clusters:
                clusters.append([word])
                continue
            last_center = (clusters[-1][0]["x0"] + clusters[-1][0]["x1"]) / 2
            current_center = (word["x0"] + word["x1"]) / 2
            if abs(current_center - last_center) <= 25:
                clusters[-1].append(word)
            else:
                clusters.append([word])

        col_centers = [
            sum((w["x0"] + w["x1"]) / 2 for w in cluster) / len(cluster) for cluster in clusters
        ]

        if not col_centers:
            return header, []

        new_header = []
        for cluster in clusters:
            cluster.sort(key=lambda w: (w["top"], w["x0"]))
            label = clean_spaces(" ".join(w["text"] for w in cluster))
            new_header.append(label)

        header = new_header if new_header else header
        items: List[Dict] = []
        name_boundary = min(col_centers) - 8

        last_item: Optional[Dict] = None
        for line in lines[header_idx + len(header_lines) :]:
            tokens = [w["text"] for w in line]
            if not tokens:
                continue
            stars = [w for w in line if "*" in w["text"]]
            name_words = [w for w in line if w["x0"] < name_boundary and "*" not in w["text"]]
            name = clean_spaces(" ".join(w["text"] for w in name_words))

            if not name and last_item and not stars:
                tail = clean_spaces(" ".join(t for t in tokens if "*" not in t))
                if tail:
                    last_item["name"] = clean_spaces(f"{last_item['name']} {tail}")
                continue

            if not name and not stars:
                continue

            flags = [False] * len(col_centers)
            for star in stars:
                star_center = (star["x0"] + star["x1"]) / 2
                idx = min(range(len(col_centers)), key=lambda i: abs(col_centers[i] - star_center))
                if abs(col_centers[idx] - star_center) <= 35:
                    flags[idx] = True

            item = {"name": name or clean_spaces(" ".join(tokens)), "flags": flags}
            items.append(item)
            last_item = item

        return header, items

    header: Optional[List[str]] = None
    items: List[Dict] = []
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        for page in pdf.pages:
            tables = extract_tables(page)
            parsed = False
            for table in tables:
                rows = [[normalize_cell(cell) for cell in row] for row in table if row]
                if not rows:
                    continue
                header_row = None
                for row in rows:
                    if is_header_row(row):
                        header_row = row
                        break
                if header_row:
                    header = [normalize_cell(cell) for cell in header_row if cell]
                    header = header[1:] if header and "namirnica" in normalize_for_match(header[0]) else header
                    for row in rows[rows.index(header_row) + 1 :]:
                        parsed_row = parse_table_row(row, header)
                        if parsed_row:
                            items.append(parsed_row)
                    parsed = True
                    break
            if parsed:
                continue

            header, page_items = parse_by_positions(page, header)
            items.extend(page_items)

    allergens = header or []
    normalized_items = []
    for item in items:
        flags = item.get("flags", [])
        contains = [allergens[i] for i, flag in enumerate(flags) if flag and i < len(allergens)]
        normalized_items.append(
            {
                "name": item.get("name", ""),
                "flags": flags,
                "contains": contains,
            }
        )

    return {"allergens": allergens, "items": normalized_items}


def write_json(path: pathlib.Path, data: Dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Preuzimanje i parsiranje jelovnika.")
    parser.add_argument("--year", type=int, default=2026, help="Godina jelovnika (default 2026).")
    parser.add_argument("--month", type=int, default=1, help="Mesec jelovnika (default 1).")
    parser.add_argument(
        "--menu-pdf-url",
        default=None,
        help="URL PDF-a sa mesecnim jelovnikom (ako nije zadat, uzima se sa stranice).",
    )
    parser.add_argument(
        "--ingredients-pdf-url",
        default=None,
        help="URL PDF-a sa sastavom namirnica (ako nije zadat, uzima se sa stranice).",
    )
    parser.add_argument(
        "--allergens-pdf-url",
        default=None,
        help="URL PDF-a sa alergen info (ako nije zadat, uzima se sa stranice).",
    )
    parser.add_argument("--output-dir", default="data", help="Direktorijum za JSON izlaz.")
    parser.add_argument(
        "--git-push",
        action="store_true",
        help='Na kraju pokreni "git commit -am" sa timestamp porukom i "git push".',
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    output_dir = pathlib.Path(args.output_dir)

    page_url = month_page_url(args.year, args.month)
    print(f"[1/5] Preuzimam izmenu jelovnika sa {page_url}")
    menu_changes_html = fetch_html(page_url)
    menu_changes = parse_menu_changes(menu_changes_html)
    menu_changes.update({"source": page_url, "year": args.year, "month": args.month})
    write_json(output_dir / "menu_changes.json", menu_changes)

    pdf_links = find_pdf_urls_after_marker(
        menu_changes_html, page_url, ["izmena jelovnika", "измена јеловника"], max_links=3
    )

    menu_pdf_url = args.menu_pdf_url or (pdf_links[0] if len(pdf_links) > 0 else None)
    if not menu_pdf_url:
        menu_pdf_url = find_monthly_menu_pdf_url(menu_changes_html, page_url)
    if not menu_pdf_url:
        raise RuntimeError("Nije pronadjen PDF jelovnika na stranici i URL nije prosledjen.")

    print(f"[2/5] Preuzimam PDF jelovnika sa {menu_pdf_url}")
    monthly_pdf_bytes = fetch_bytes(menu_pdf_url)
    monthly_menu = parse_monthly_menu(monthly_pdf_bytes)
    monthly_menu.update({"source": menu_pdf_url, "year": args.year, "month": args.month})
    write_json(output_dir / "monthly_menu.json", monthly_menu)

    ingredients_pdf_url = args.ingredients_pdf_url
    if not ingredients_pdf_url:
        ingredients_pdf_url = find_pdf_url_by_keywords(
            menu_changes_html,
            page_url,
            [
                "sastav namirnica",
                "sastav namirnica u jelima",
                "namirnica",
                "namirnice",
                "\u0441\u0430\u0441\u0442\u0430\u0432 \u043d\u0430\u043c\u0438\u0440\u043d\u0438\u0446\u0430",
                "\u0441\u0430\u0441\u0442\u0430\u0432 \u043d\u0430\u043c\u0438\u0440\u043d\u0438\u0446\u0430 \u0443 \u0458\u0435\u043b\u0438\u043c\u0430",
                "\u043d\u0430\u043c\u0438\u0440\u043d\u0438\u0446\u0430",
                "\u043d\u0430\u043c\u0438\u0440\u043d\u0438\u0446\u0435",
            ],
        )
    if not ingredients_pdf_url:
        ingredients_pdf_url = DEFAULT_INGREDIENTS_PDF_URL
    if not ingredients_pdf_url:
        raise RuntimeError("Nije pronadjen PDF sastava namirnica na stranici i URL nije prosledjen.")

    print(f"[3/5] Preuzimam PDF sastava namirnica sa {ingredients_pdf_url}")
    ingredients_pdf_bytes = fetch_bytes(ingredients_pdf_url)
    ingredients = parse_ingredients(ingredients_pdf_bytes)
    ingredients.update({"source": ingredients_pdf_url})
    write_json(output_dir / "ingredients.json", ingredients)

    allergens_pdf_url = args.allergens_pdf_url
    if not allergens_pdf_url:
        allergens_pdf_url = find_pdf_url_by_keywords(
            menu_changes_html,
            page_url,
            [
                "alergen",
                "alergeni",
                "alergen info",
                "informacije o alergenima",
                "\u0430\u043b\u0435\u0440\u0433\u0435\u043d",
                "\u0430\u043b\u0435\u0440\u0433\u0435\u043d\u0438",
            ],
        )
    if not allergens_pdf_url:
        fallback = find_pdf_urls_after_marker(
            menu_changes_html,
            page_url,
            [
                "alergen",
                "alergeni",
                "alergen info",
                "informacije o alergenima",
                "\u0430\u043b\u0435\u0440\u0433\u0435\u043d",
                "\u0430\u043b\u0435\u0440\u0433\u0435\u043d\u0438",
            ],
            max_links=1,
        )
        allergens_pdf_url = fallback[0] if fallback else None
    if not allergens_pdf_url:
        allergens_pdf_url = pdf_links[2] if len(pdf_links) > 2 else None
    if not allergens_pdf_url:
        raise RuntimeError("Nije pronadjen PDF sa alergen info na stranici i URL nije prosledjen.")

    print(f"[4/5] Preuzimam PDF alergen info sa {allergens_pdf_url}")
    allergens_pdf_bytes = fetch_bytes(allergens_pdf_url)
    allergens = parse_allergens(allergens_pdf_bytes)
    allergens.update({"source": allergens_pdf_url})
    write_json(output_dir / "allergens.json", allergens)

    meta = {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "source_updated_at": parse_source_updated_at(menu_changes_html),
        "month": args.month,
        "year": args.year,
        "sources": {
            "page": page_url,
            "menu_pdf": menu_pdf_url,
            "ingredients_pdf": ingredients_pdf_url,
            "allergens_pdf": allergens_pdf_url,
        },
    }
    write_json(output_dir / "metadata.json", meta)
    print(f"[5/5] Završeno. JSON fajlovi su u {output_dir.resolve()}")

    if args.git_push:
        try:
            status = subprocess.run(
                ["git", "status", "--porcelain"],
                capture_output=True,
                text=True,
                check=False,
            ).stdout.strip().splitlines()
            changed_files = {line.strip().split(maxsplit=1)[-1] for line in status if line.strip()}
            if not changed_files:
                print("[git] Nema izmena za commit.")
                return
            only_meta = changed_files == {"data/metadata.json"} or changed_files == {"metadata.json"}
            if only_meta:
                metadata_path = next(iter(changed_files))
                previous = subprocess.run(
                    ["git", "show", f"HEAD:{metadata_path}"],
                    capture_output=True, text=True, encoding="utf-8", check=True,
                )
                if json.loads(previous.stdout).get("source_updated_at") == meta["source_updated_at"]:
                    print("[git] Samo vreme preuzimanja izmenjeno, preskačem commit")
                    return
            ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
            msg = f"json refresh {ts}"
            subprocess.run(["git", "add", "."], check=True)
            subprocess.run(["git", "commit", "-am", msg], check=True)
            subprocess.run(["git", "push"], check=True)
            print("[git] commit/push odrađen.")
        except Exception as exc:
            print(f"[git] Greška pri commit/push: {exc}")
            raise
        send_notification(output_dir / "metadata.json")


if __name__ == "__main__":
    main()
