"""Lecture locale d'une capture et attribution des mots aux régions détectées."""

import json
import re
import subprocess
import unicodedata
from collections import defaultdict
from decimal import Decimal
from functools import cache
from pathlib import Path

import pytesseract
from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageStat

from .models import STATS_UNCERTAIN, TOTW_RARE_TYPE, CardReading, Challenge, Condition, OcrInput
from .players import BASE_STATS, find_candidates, find_vision_candidates, normalize_name

POSITIONS = {
    "G": "GK",
    "DG": "LB",
    "DD": "RB",
    "DC": "CB",
    "MDC": "CDM",
    "MC": "CM",
    "MOC": "CAM",
    "MG": "LM",
    "MD": "RM",
    "AG": "LW",
    "AD": "RW",
    "BU": "ST",
}


def ocr_words(image, *, lang, scale, psm=11, x=0, y=0, digits=False):
    data = pytesseract.image_to_data(
        image,
        lang=lang,
        config=f"--psm {psm}" + (" -c tessedit_char_whitelist=0123456789" if digits else ""),
        output_type=pytesseract.Output.DICT,
        timeout=20,
    )
    return [
        {
            "text": text.strip(),
            "confidence": max(0, float(data["conf"][i])) / 100,
            "x": x + data["left"][i] / scale,
            "y": y + data["top"][i] / scale,
            "width": data["width"][i] / scale,
            "height": data["height"][i] / scale,
            "line": (data["block_num"][i], data["par_num"][i], data["line_num"][i]),
        }
        for i, text in enumerate(data["text"])
        if text.strip()
    ]


def retry_club_rating(image, box, lang):
    # Deux segmentations doivent s'accorder sur les deux chiffres.
    crop = ImageOps.autocontrast(image.crop((box.x, box.y, box.x + box.width, box.y + box.height)))
    if ImageStat.Stat(crop).median[0] < 128:
        crop = ImageOps.invert(crop)
    crop = crop.resize((box.width * 3, box.height * 3), Image.Resampling.LANCZOS)

    def read(source, psm):
        return ocr_words(
            ImageOps.expand(source, border=18, fill=255),
            lang=lang,
            scale=3,
            psm=psm,
            x=box.x - 6,
            y=box.y - 6,
            digits=True,
        )

    word = read(crop, 8)
    if len(word) != 1 or not re.fullmatch(r"[1-9]\d", word[0]["text"]):
        return []
    for source in (crop, crop.point(lambda pixel: 0 if pixel < 135 else 255)):
        match = read(source, 7)
        if len(match) == 1 and match[0]["text"] == word[0]["text"]:
            best = max((match, word), key=lambda result: result[0]["confidence"])
            if best[0]["confidence"] >= 0.75:
                return best
    return []


def retry_club_rating_glyphs(image, box, lang):
    """Isoler deux chiffres alignés lorsque le décor gêne la lecture de la note."""
    import cv2
    import numpy as np

    w, h = box.width, box.height
    x, y = max(0, box.x - round(0.12 * w)), max(0, box.y - round(0.24 * h))
    right = min(image.width, box.x + w + round(0.12 * w))
    crop = np.asarray(image.crop((x, y, right, box.y + h)))
    _, binary = cv2.threshold(crop, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    votes = defaultdict(dict)
    for mask in (
        binary,
        255 - binary,
        np.uint8(crop < 90) * 255,
        np.uint8(crop > 220) * 255,
        np.uint8(crop > 170) * 255,
    ):
        _, labels, components, _ = cv2.connectedComponentsWithStats(mask)
        digits = sorted(
            (left, top, width, height, index)
            for index, (left, top, width, height, area) in enumerate(components[1:], 1)
            if 0.51 * h <= height <= 1.13 * h
            and 0.13 * w <= width <= 0.53 * w
            and 0.16 * width * height < area < 0.90 * width * height
            and top + height < mask.shape[0]
            and left >= (box.x - x) / 4
        )
        for (left, top, width, height, first), (second_x, second_y, sw, sh, second) in zip(
            digits, digits[1:], strict=False
        ):
            if (
                not -0.08 * w <= second_x - left - width <= 0.22 * w
                or abs(top + height - second_y - sh) > 0.16 * h
                or abs(height - sh) > 0.22 * h
            ):
                continue
            top_edge, bottom = min(top, second_y), max(top + height, second_y + sh)

            def read(mask, psm, dx, dy):
                glyphs = Image.fromarray(np.uint8(mask) * 255)
                enlarged = ImageOps.expand(
                    glyphs.resize((glyphs.width * 4, glyphs.height * 4), Image.Resampling.LANCZOS),
                    border=12,
                    fill=255,
                )
                return ocr_words(
                    enlarged,
                    lang=lang,
                    scale=4,
                    psm=psm,
                    x=x + dx - 3,
                    y=y + dy - 3,
                    digits=True,
                )

            numbers = labels[top_edge:bottom, left : second_x + sw]
            reads = [
                read((numbers != first) & (numbers != second), psm, left, top_edge)
                for psm in (7, 8)
            ]
            for result in reads:
                if (
                    len(result) == 1
                    and re.fullmatch(r"[1-9]\d", result[0]["text"])
                    and result[0]["confidence"] >= 0.65
                ):
                    evidence = np.uint8((numbers == first) | (numbers == second)).tobytes()
                    confirmed = votes[result[0]["text"]]
                    if evidence not in confirmed or (
                        result[0]["confidence"] > confirmed[evidence][0]["confidence"]
                    ):
                        confirmed[evidence] = result
            if (
                all(
                    len(words) == 1 and re.fullmatch(r"[1-9]\d", words[0]["text"])
                    for words in reads
                )
                and reads[0][0]["text"] == reads[1][0]["text"]
            ):
                best = max(reads, key=lambda words: words[0]["confidence"])
                if best[0]["confidence"] >= 0.75:
                    return best
            # Deux chiffres voisins peuvent être fusionnés par Tesseract, même s'ils sont séparés.
            a = read(labels[top : top + height, left : left + width] != first, 10, left, top)
            b = read(
                labels[second_y : second_y + sh, second_x : second_x + sw] != second,
                10,
                second_x,
                second_y,
            )
            if (
                len(a) == len(b) == 1
                and re.fullmatch(r"[1-9]", a[0]["text"])
                and re.fullmatch(r"[0-9]", b[0]["text"])
                and min(a[0]["confidence"], b[0]["confidence"]) >= 0.85
            ):
                return [
                    {
                        **a[0],
                        "text": a[0]["text"] + b[0]["text"],
                        "confidence": min(a[0]["confidence"], b[0]["confidence"]),
                        "width": float(second_x + sw - left),
                        "height": float(bottom - top_edge),
                    }
                ]
    if len(votes) == 1:
        masks = next(iter(votes.values()))
        if len(masks) >= 2:
            best = max(masks.values(), key=lambda words: words[0]["confidence"])
            if best[0]["confidence"] >= 0.88:
                return best
    return []


def retry_club_name(image, box, lang):
    """Relire les lettres claires et écarter un pictogramme séparé à leur droite."""
    import cv2
    import numpy as np

    crop = np.asarray(image.crop((box.x, box.y, box.x + box.width, box.y + box.height)))
    _, _, components, _ = cv2.connectedComponentsWithStats(np.uint8(crop > 200))
    glyphs = sorted(
        (x, y, w, h)
        for x, y, w, h, area in components[1:]
        if h >= box.height * 0.35 and area >= h * h * 0.06
    )
    for i, (x, _, w, h) in enumerate(glyphs[1:], 1):
        earlier = glyphs[:i]
        letter_height = np.median([letter[3] for letter in earlier])
        if (
            0.78 * h <= w <= 1.18 * h
            and w >= 0.96 * letter_height
            and h >= 1.07 * letter_height
            and x > max(left + width for left, _, width, _ in earlier) + 1
        ):
            crop = crop[:, :x]
            break
    readings = defaultdict(list)
    for threshold, scale in ((190, 2), (218, 2), (237, 3)):
        tile = Image.fromarray(np.uint8(crop < threshold) * 255)
        tile = ImageOps.expand(
            tile.resize((tile.width * scale, tile.height * scale), Image.Resampling.LANCZOS),
            border=12,
            fill=255,
        )
        words = ocr_words(
            tile, lang=lang, scale=scale, psm=7, x=box.x - 12 / scale, y=box.y - 12 / scale
        )
        letters = [word for word in words if any(c.isalpha() for c in word["text"])]
        if letters:
            readings[normalize_name(" ".join(w["text"] for w in letters))].append(letters)
    return max(
        (words for sources in readings.values() if len(sources) >= 2 for words in sources),
        key=lambda words: min(word["confidence"] for word in words),
        default=[],
    )


@cache
def latin_model_available():
    # pytesseract filtre les identifiants contenant le séparateur des modèles de script.
    try:
        languages = subprocess.run(
            [pytesseract.pytesseract.tesseract_cmd, "--list-langs"],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return "script/Latin" in languages.stdout.splitlines()


def retry_club_rating_color(image, box, lang):
    """Isoler les chiffres blancs ou dorés des fonds de cartes spéciales."""
    import cv2
    import numpy as np

    x, y = max(0, box.x - 2), max(0, box.y - 2)
    pixels = np.asarray(image.crop((x, y, box.x + box.width, box.y + box.height)))
    red, green, blue = pixels.astype(np.int16).transpose(2, 0, 1)
    hue, saturation, value = cv2.cvtColor(pixels, cv2.COLOR_RGB2HSV).transpose(2, 0, 1)
    masks = (
        (red > 165) & (green > 135) & (red - blue > 25) & (green - blue > 22),
        (hue > 17) & (hue < 39) & (saturation > 34) & (value > 190),
        (red > 205) & (green > 205) & (blue > 205),
        (saturation < 65) & (value > 208),
        value > 239,
    )
    readings = defaultdict(list)
    for mask in masks:
        if not np.any(mask):
            continue
        tile = Image.fromarray(np.uint8(~mask) * 255)
        for scale in (2, 4):
            crop = ImageOps.expand(
                tile.resize((tile.width * scale, tile.height * scale), Image.Resampling.LANCZOS),
                border=12,
                fill=255,
            )
            words = ocr_words(
                crop,
                lang=lang,
                scale=scale,
                psm=7,
                x=x - 12 / scale,
                y=y - 12 / scale,
                digits=True,
            )
            if (
                len(words) == 1
                and re.fullmatch(r"[1-9]\d", words[0]["text"])
                and words[0]["confidence"] >= 0.85
            ):
                readings[words[0]["text"]].append(words)
                break
    if len(readings) == 1:
        agreeing = next(iter(readings.values()))
        if len(agreeing) >= 2:
            return max(agreeing, key=lambda words: words[0]["confidence"])
    return []


def retry_club_rating_line(image, box, lang):
    top = max(0, box.y - 2)
    bottom = min(image.height, box.y + box.height + round(box.height * 0.08))
    crop = ImageOps.autocontrast(image.crop((box.x, top, box.x + box.width, bottom)))
    if ImageStat.Stat(crop).median[0] < 128:
        crop = ImageOps.invert(crop)
    crop = ImageOps.expand(
        crop.resize((crop.width * 4, crop.height * 4), Image.Resampling.LANCZOS),
        border=24,
        fill=255,
    )
    votes = defaultdict(list)
    for psm in (6, 8, 13):
        words = ocr_words(crop, lang=lang, scale=4, psm=psm, x=box.x - 6, y=top - 6, digits=True)
        if len(words) == 1 and re.fullmatch(r"[1-9]\d", words[0]["text"]):
            votes[words[0]["text"]].append(words)
    if len(votes) == 1:
        agreeing = next(iter(votes.values()))
        if len(agreeing) >= 2:
            best = max(agreeing, key=lambda words: words[0]["confidence"])
            if best[0]["confidence"] >= 0.75:
                return best
    return []


def club_stat_line(image, box, words, lang):
    groups = (list(BASE_STATS)[:6], list(BASE_STATS)[6:])
    middle = box.y + round(box.height * 0.51)
    labels = set(" ".join(w["text"].upper() for w in words).split())
    group = max(groups, key=lambda group: len(set(group) & labels))
    if len(set(group) & labels) < 4:
        strip = image.crop((box.x, box.y, box.x + box.width, middle))
        strip = ImageOps.autocontrast(strip).resize((strip.width * 2, strip.height * 2))
        labels = set(
            " ".join(
                word["text"].upper() for word in ocr_words(strip, lang=lang, scale=2, psm=7)
            ).split()
        )
        group = max(groups, key=lambda group: len(set(group) & labels))
    if len(set(group) & labels) < 3 or len(set(groups[0]) & labels) == len(set(groups[1]) & labels):
        return None

    # Les chiffres blancs se lisent séparément des petits intitulés gris.
    bottom = box.y + round(box.height * 0.96)
    tile = image.crop((box.x, middle, box.x + box.width, bottom))

    def read(tile, threshold, scale, left, psm=7):
        patch = ImageOps.expand(
            tile.point([255] * threshold + [0] * (256 - threshold)).resize(
                (tile.width * scale, tile.height * scale), Image.Resampling.LANCZOS
            ),
            border=12,
            fill=255,
        )
        return ocr_words(
            patch, lang=lang, scale=scale, psm=psm, x=left - 12 / scale, y=middle - 12 / scale
        )

    passes = [read(tile, threshold, scale, box.x) for threshold, scale in ((165, 2), (205, 3))]
    results = []
    for cell in range(6):
        readings = [row[cell] for row in passes if len(row) == 6]
        reliable = stat_cell(readings)
        if reliable is None:
            left = round(cell * box.width * 0.158)
            crop = tile.crop((left, 0, left + round(box.width * 0.15), tile.height))
            for threshold, scale, mode in ((165, 3, 7), (190, 4, 8)):
                seen = read(crop, threshold, scale, box.x + left, mode)
                if len(seen) == 1:
                    readings.extend(seen)
            reliable = stat_cell(readings)
        if reliable is None:
            return None
        results.append(reliable)
    return group, results


def stat_cell(words):
    numbers = defaultdict(list)
    for word in words:
        if re.fullmatch(r"\d{1,2}", word["text"]):
            numbers[word["text"]].append(word)
    ranked = sorted(
        numbers.values(),
        key=lambda votes: (len(votes), max(w["confidence"] for w in votes)),
        reverse=True,
    )
    if not ranked:
        return None
    best = max(ranked[0], key=lambda word: word["confidence"])
    cutoff = 0.45 if len(ranked[0]) >= 2 else 0.82
    if best["confidence"] >= cutoff and (len(ranked) == 1 or len(ranked[0]) > len(ranked[1])):
        return best
    return None


def read_regions(path, spec: OcrInput, *, lang="eng", words=None, club_vision=False) -> list[dict]:
    with Image.open(path) as image:
        for region in spec.regions:
            box = region.bbox
            if box.x + box.width > image.width or box.y + box.height > image.height:
                raise ValueError(f"Région hors de l'image : {region.element_id}/{region.field}.")
        # Premier passage global ; les petits champs incertains sont ensuite relus isolément.
        original = ImageOps.grayscale(image)
        color = image.convert("RGB") if club_vision else None
        prepared = ImageOps.autocontrast(original).resize(
            (image.width * 2, image.height * 2), Image.Resampling.LANCZOS
        )
        if words is None:
            words = ocr_words(prepared, lang=lang, scale=2)
    results = []
    for region in spec.regions:
        box, lines, selected = region.bbox, defaultdict(list), []
        for word in words:
            x, y = word["x"] + word["width"] / 2, word["y"] + word["height"] / 2
            if box.x <= x < box.x + box.width and box.y <= y < box.y + box.height:
                selected.append(word)
                lines[word["line"]].append(word["text"])
        method = "global"
        if region.field == "name":
            # Les pictogrammes isolés à côté du nom ne sont pas des lettres du joueur.
            selected = [w for w in selected if any(c.isalpha() for c in w["text"])]
        elif region.field == "rating":
            numbers = [w for w in selected if re.fullmatch(r"[1-9]\d?", w["text"])]
            if len(numbers) == 1:
                selected = numbers
        lines = defaultdict(list)
        for word in selected:
            lines[word["line"]].append(word["text"])
        rating_bad = region.field == "rating" and not re.fullmatch(
            r"[1-9]\d?", " ".join(w["text"] for w in selected)
        )
        if region.field in {
            "name",
            "rating",
            "position",
            "stats",
            "item_score",
            "requirements",
        } and (rating_bad or min((w["confidence"] for w in selected), default=0) < 0.75):
            # Les petits chiffres demandent plus de pixels et une marge sur les fonds décorés.
            scale, margin = (6, 5) if region.field == "rating" else (3, 0)
            crop = prepared.crop(
                (box.x * 2, box.y * 2, (box.x + box.width) * 2, (box.y + box.height) * 2)
            ).resize((box.width * scale, box.height * scale), Image.Resampling.LANCZOS)
            if region.field == "rating":
                # Uniformiser la polarité : les notes peuvent être noires ou blanches sur la carte.
                # Partir des pixels d'origine évite deux rééchantillonnages des petits chiffres.
                crop = original.crop((box.x, box.y, box.x + box.width, box.y + box.height)).resize(
                    (box.width * scale, box.height * scale), Image.Resampling.LANCZOS
                )
                crop = ImageOps.autocontrast(crop)
                if ImageStat.Stat(crop).median[0] < 128:
                    crop = ImageOps.invert(crop)
            crop = ImageOps.expand(
                crop, border=margin * scale, fill=255 if region.field == "rating" else 0
            )
            retry = ocr_words(
                crop,
                lang=lang,
                scale=scale,
                psm=6 if region.field in {"requirements", "stats"} else 7,
                x=box.x - margin,
                y=box.y - margin,
                **({"digits": True} if region.field == "rating" else {}),
            )
            if region.field == "name" and retry and not retry[-1]["text"][-1].isalpha():
                # Un pictogramme collé au nom peut être relu comme « @ » : rogner ses caractères,
                # puis laisser Tesseract recalculer la confiance sur les lettres, sans la forcer.
                chars = pytesseract.image_to_boxes(
                    crop,
                    lang=lang,
                    config="--psm 7",
                    output_type=pytesseract.Output.DICT,
                    timeout=20,
                )
                letters = [i for i, c in enumerate(chars["char"]) if c.isalpha()]
                if letters and letters[-1] < len(chars["char"]) - 1:
                    right = max(chars["right"][: letters[-1] + 1])
                    retry = ocr_words(
                        crop.crop((0, 0, right, crop.height)),
                        lang=lang,
                        scale=scale,
                        psm=7,
                        x=box.x,
                        y=box.y,
                    )
            # Une seconde lecture ne devient jamais fiable simplement parce qu'elle est différente.
            retry_valid = region.field != "rating" or re.fullmatch(
                r"[1-9]\d?", " ".join(w["text"] for w in retry)
            )
            if retry_valid and (
                rating_bad
                or min((w["confidence"] for w in retry), default=0)
                > min((w["confidence"] for w in selected), default=0)
            ):
                selected, lines, method = retry, defaultdict(list), "region"
                for word in retry:
                    lines[word["line"]].append(word["text"])
        if (
            club_vision
            and region.field == "rating"
            and (
                len(selected) != 1
                or not re.fullmatch(r"[1-9]\d", selected[0]["text"])
                or selected[0]["confidence"] < 0.75
            )
            and (
                retry := retry_club_rating(original, box, lang)
                or retry_club_rating_glyphs(original, box, lang)
                or retry_club_rating_line(original, box, lang)
                or retry_club_rating_color(color, box, lang)
            )
        ):
            selected, method = retry, "region"
            lines = {retry[0]["line"]: [retry[0]["text"]]}
        if (
            club_vision
            and region.field == "name"
            and min((w["confidence"] for w in selected), default=0) < 0.75
        ):
            languages = [lang]
            if "script/Latin" not in lang.split("+") and latin_model_available():
                languages.append("script/Latin")
            for language in languages:
                retry = retry_club_name(original, box, language)
                if min((w["confidence"] for w in retry), default=0) >= 0.75:
                    selected, method = retry, "region"
                    lines = {retry[0]["line"]: [w["text"] for w in retry]}
                    break
        if (
            club_vision
            and region.field == "stats"
            and (retry := club_stat_line(original, box, selected, lang))
        ):
            labels, selected = retry
            method = "stat-columns"
            lines = {0: labels, 1: [word["text"] for word in selected]}
        results.append(
            {
                "element_id": region.element_id,
                "field": region.field,
                "text": "\n".join(" ".join(line) for line in lines.values()),
                "confidence": min((w["confidence"] for w in selected), default=0),
                "bbox": box.model_dump(),
                "words": selected,
                "method": method,
            }
        )
    return results


def analyze(
    path, spec: OcrInput, db, *, lang="eng", minimum=0.75, regions=None, club_vision=False
) -> dict:
    if not 0 <= minimum <= 1:
        raise ValueError("Le seuil de confiance doit être compris entre 0 et 1.")
    # Un passage OCR existant peut être réutilisé, sans relire l'image.
    if regions is None:
        regions = read_regions(path, spec, lang=lang, club_vision=club_vision)
    grouped = defaultdict(dict)
    for region in regions:
        if region["field"] in {"name", "rating", "position", "stats", "item_score"}:
            grouped[region["element_id"]][region["field"]] = region
    cards = []
    for element_id, fields in grouped.items():
        issues = [
            f"Champ absent ou incertain : {key}"
            for key in ("name", "rating")
            if key not in fields or fields[key]["confidence"] < minimum
        ]
        reading = None
        if not issues:
            name, rating = fields["name"]["text"].strip(), fields["rating"]["text"].strip()
            # Retirer la ponctuation d'un pictogramme final ; le texte OCR brut reste dans regions.
            while name and not name[-1].isalpha():
                name = name[:-1]
            rating_pattern = r"[1-9]\d" if club_vision else r"[1-9]\d?"
            if not any(c.isalpha() for c in name) or not re.fullmatch(rating_pattern, rating):
                issues.append("Le nom ou la note doit être relu.")
            else:
                values = {
                    "capture_id": spec.capture_id,
                    "element_id": element_id,
                    "name": name,
                    "rating": int(rating),
                    "confidence": min(fields[k]["confidence"] for k in ("name", "rating")),
                }
                # Saber peut compléter la lecture par les attributs visuels des logos/cartes.
                values.update(spec.attributes.get(element_id, {}))
                position = fields.get("position")
                if position and position["confidence"] >= minimum:
                    value = position["text"].strip().upper()
                    if club_vision:
                        match = re.fullmatch(r"([A-Z]{2,3})(?:\s*[^\w]+)?", value)
                        value = match[1] if match else ""
                    values["position"] = POSITIONS.get(value, value)
                    if not value:
                        values.pop("position")
                stats = fields.get("stats")
                if stats:
                    # Les six intitulés et leurs valeurs doivent être lisibles, dans cet ordre.
                    tokens = stats["text"].upper().split()
                    labels, numbers = tokens[:6], tokens[6:]
                    if (
                        (
                            stats["confidence"] < minimum
                            and not (club_vision and stats.get("method") == "stat-columns")
                        )
                        or len(numbers) != 6
                        or labels not in [list(BASE_STATS)[:6], list(BASE_STATS)[6:]]
                        or any(not re.fullmatch(r"\d{1,2}", n) for n in numbers)
                    ):
                        issues.append(STATS_UNCERTAIN)
                    else:
                        values["stats"] = dict(zip(labels, map(int, numbers), strict=True))
                        values["confidence"] = min(values["confidence"], stats["confidence"])
                score = fields.get("item_score")
                if score and score["confidence"] >= minimum:
                    try:
                        value = number(
                            re.sub(r"^\s*(?:item\s+)?score\s*:\s*", "", score["text"], flags=re.I)
                        )
                        if value <= 0:
                            raise ValueError("Score non positif.")
                        values["item_score"] = value
                        values["confidence"] = min(values["confidence"], score["confidence"])
                    except ValueError:
                        issues.append("Item Score à relire.")
                reading = CardReading.model_validate(values)
        candidates = (
            (find_vision_candidates if club_vision else find_candidates)(db, reading)
            if reading and (not issues or (club_vision and issues == [STATS_UNCERTAIN]))
            else []
        )
        cards.append(
            {
                "element_id": element_id,
                "reading": reading.model_dump() if reading else None,
                "candidate_ids": [c["id"] for c in candidates],
                "issues": issues,
                "needs_confirmation": True,
            }
        )
    # Les textes bruts et les confiances restent disponibles pour corriger une lecture.
    return {
        "capture_id": spec.capture_id,
        "regions": regions,
        "cards": cards,
        "positions": spec.positions,
    }


def number(text):
    value = text.strip().replace(" ", "").replace("\u00a0", "")
    if re.fullmatch(r"\d+(?:[.,]\d+)?[kKmM]", value):
        amount = Decimal(value[:-1].replace(",", ".")) * (
            1000 if value[-1].lower() == "k" else 1000000
        )
        if amount != amount.to_integral_value():
            raise ValueError("Le score doit être entier.")
        return int(amount)
    if not re.fullmatch(r"\d+(?:[,.]\d{3})*", value):
        raise ValueError(f"Nombre incertain : {text}")
    return int(value.replace(",", "").replace(".", ""))


def catalogue_targets(db):
    targets, populated, names = defaultdict(set), defaultdict(set), defaultdict(set)

    def add(kind, identifier, name, known):
        entity = kind, identifier
        key = normalize_name(name)
        targets[key].add(entity)
        names[entity].add(name)
        if known:
            populated[key].add(entity)

    for kind, identifier, name, count in db.execute(
        "SELECT kind, id, name, player_count FROM catalogue_entities"
    ):
        add(kind, identifier, name, count)
    for row in db.execute("SELECT data FROM cards"):
        card = json.loads(row["data"])
        for field in ("nation", "league", "club"):
            name, identifier = card.get(f"{field}_name"), card.get(f"{field}_id")
            if name and identifier:
                add(field, identifier, name, True)
    return targets, populated, names


def entity_words(name):
    words = (normalize_name(word) for word in re.findall(r"[^\W_]+", name))
    return tuple("utd" if word == "united" else word for word in words if word)


def entity_name_matches(label, name, kind):
    expected, candidate = entity_words(label), entity_words(name)
    if expected == candidate:
        return bool(expected)
    if kind == "club" and abs(len(expected) - len(candidate)) == 1:
        shorter, longer = sorted((expected, candidate), key=len)
        # EA et le catalogue peuvent diverger sur la présence d'une année de fondation.
        if shorter and (
            (longer[1:] == shorter and re.fullmatch(r"(?:18|19|20)\d{2}", longer[0]))
            or (longer[:-1] == shorter and re.fullmatch(r"(?:18|19|20)\d{2}", longer[-1]))
        ):
            return True
    # Une abréviation doit laisser au moins un mot exact. L'appelant exige une identité unique.
    return (
        len(expected) == len(candidate) >= 2
        and any(a == b for a, b in zip(expected, candidate, strict=True))
        and all(
            a == b or (len(a) >= 3 and a.isalpha() and b.startswith(a))
            for a, b in zip(expected, candidate, strict=True)
        )
    )


def resolve_targets(label, catalogue):
    targets, populated, names = catalogue
    known = set().union(*populated.values())

    def lookup(name, field=None):
        key = normalize_name(name)
        matches = {t for t in targets.get(key, ()) if field is None or t[0] == field}
        # Le fournisseur liste aussi des homonymes sans carte Ultimate Team.
        if matches:
            return (matches & populated.get(key, set())) or matches
        if key:
            matches = {
                (kind, identifier)
                for (kind, identifier), display_names in names.items()
                if (field is None or kind == field)
                and any(entity_name_matches(name, display, kind) for display in display_names)
            }
        return (matches & known) or matches

    if matches := lookup(label):
        if len(matches) == 1:
            return next(iter(matches))
        raise ValueError(f"Nom « {label} » ambigu dans le catalogue.")

    options = []
    for name in re.split(r"\s+(?:or|ou)\s+", label, flags=re.I):
        matches = lookup(name)
        if not matches and (
            explicit := re.fullmatch(
                r"(nation|pays|nationalit[eé]|league|ligue|club)(?:\s*:\s*|\s+)(.+)", name, re.I
            )
        ):
            kind, value = explicit.groups()
            field = {"club": "club", "league": "league", "ligue": "league"}.get(
                kind.lower(), "nation"
            )
            if re.fullmatch(r"(?:id\s*)?#?\d+", value, re.I):
                matches = {(field, int(re.sub(r"\D", "", value)))}
            else:
                matches = lookup(value, field)
        if not matches:
            raise ValueError(f"Nom « {name} » absent du catalogue.")
        options.append(matches)
    fields = set.intersection(*({field for field, _ in matches} for matches in options))
    if not fields:
        raise ValueError(f"Alternative entre types de critères différents : {label}")
    if len(fields) == 1:
        field = fields.pop()
        choices = [
            {identifier for kind, identifier in matches if kind == field} for matches in options
        ]
        if all(len(ids) == 1 for ids in choices):
            ids = sorted(set.union(*choices))
            return field, ids[0] if len(ids) == 1 else ids
    raise ValueError(f"Nom « {label} » ambigu dans le catalogue.")


def parse_requirements(text, db, *, positions, market, budget):
    # On reconnaît des types de conditions, jamais le nom d'un SBC particulier.
    labels = {
        "players": ["number of players", "number of players in the squad", "nombre de joueurs"],
        "rating": ["player rating", "minimum ovr", "note individuelle", "note des joueurs"],
        "rare": ["rare players", "joueurs rares", "cartes rares"],
        "nations": ["nationalities", "nationalities in squad", "nationalites", "countries regions"],
        "leagues": ["leagues", "leagues in squad", "ligues", "championnats"],
        "clubs": ["clubs", "clubs in squad"],
        "same_nation": [
            "players from the same nation",
            "players from the same countries regions",
            "joueurs du meme pays",
        ],
        "same_league": ["players from the same league", "joueurs de la meme ligue"],
        "same_club": ["players from the same club", "joueurs du meme club"],
        "team_rating": ["squad rating", "team rating", "note d equipe"],
        "chemistry": ["total chemistry", "chemistry", "collectif", "collectif total"],
        "item_score": ["item score", "score element", "score d element", "remaining item score"],
    }
    names = {normalize_name(label): key for key, values in labels.items() for label in values}
    rules, issues, progress, card_level, card_level_op = [], [], 0, None, "exact"
    catalogue = None
    positions = [POSITIONS.get(p.strip().upper(), p.strip().upper()) for p in positions]
    if any(p not in set(POSITIONS.values()) | {"CF", "LWB", "RWB", "LF", "RF"} for p in positions):
        issues.append("Un poste doit être relu.")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    # Tesseract peut séparer un libellé et sa valeur sur deux lignes.
    joined = []
    for line in lines:
        if joined and re.fullmatch(
            r"(?:(?:min|max|exact|minimum|maximum)\.?\s*)?[\d ,.]+", line, re.I
        ):
            joined[-1] += (" " if ":" in joined[-1] else ": ") + line
        else:
            joined.append(line)
    for line in joined:
        if normalize_name(line) in {"requirements", "conditions", "exigences"}:
            continue
        try:
            source_text = line
            # « Silver: Min. 5 Players » compte les argent, sans imposer cette qualité à tous.
            count = re.fullmatch(
                r"(gold|silver|bronze|or|argent)\s*:\s*(.+?)\s+(?:players?|joueurs?)", line, re.I
            )
            if count:
                level = {"or": "gold", "argent": "silver"}.get(count[1].lower(), count[1].lower())
                line = f"{level} players: {count[2]}"
            quality = re.fullmatch(
                r"(?:player quality|qualit[eé] des joueurs)\s*:\s*"
                r"(?:(min(?:imum)?|max(?:imum)?|exact(?:ly|ement)?)\.?\s+)?"
                r"(gold|silver|bronze|or|argent)",
                line,
                re.I,
            )
            if quality:
                level = {"or": "GOLD", "argent": "SILVER"}.get(
                    quality[2].lower(), quality[2].upper()
                )
                quality_op = (
                    "min"
                    if (quality[1] or "").lower().startswith("min")
                    else ("max" if (quality[1] or "").lower().startswith("max") else "exact")
                )
                if card_level is not None and (card_level, card_level_op) != (level, quality_op):
                    raise ValueError("Qualités de cartes contradictoires.")
                card_level, card_level_op = level, quality_op
                continue
            match = re.fullmatch(
                r"(.+?)(?:\s*:\s*|\s+(?=(?:min|max|exact)))"
                r"(?:(min(?:imum)?|max(?:imum)?|exact(?:ly|ement)?)\.?\s*)?"
                r"([\d .,]+(?:[kKmM])?(?:\s*/\s*[\d .,]+)?)(?:\s+(?:players?|joueurs?))?",
                line,
                re.I,
            )
            if not match:
                raise ValueError(f"Condition non reconnue : {line}")
            label, operator, amount = match.groups()
            op = (
                "max"
                if (operator or "").lower().startswith("max")
                else ("min" if (operator or "").lower().startswith("min") else "exact")
            )
            metric = names.get(normalize_name(label))
            target = None
            if "/" in amount:
                before, amount = amount.split("/")
                if metric == "item_score":
                    progress = number(before)
            if metric == "item_score":
                op = "min" if operator is None else op
            if metric is None:
                rated = re.fullmatch(
                    r"(?:players rated|joueurs de note)\s+(\d+)\s*(?:or higher|minimum|\+)?",
                    label,
                    re.I,
                )
                quality = normalize_name(label)
                if rated:
                    metric, target = "rated", int(rated[1])
                elif quality in {"teamoftheweek", "teamoftheweekplayers", "totw", "totwplayers"}:
                    metric, target = "rarity", TOTW_RARE_TYPE
                elif quality in {
                    "goldplayers",
                    "joueursor",
                    "silverplayers",
                    "joueursargent",
                    "bronzeplayers",
                    "joueursbronze",
                }:
                    metric = "quality"
                    target = (
                        "GOLD"
                        if quality in {"goldplayers", "joueursor"}
                        else (
                            "SILVER" if quality in {"silverplayers", "joueursargent"} else "BRONZE"
                        )
                    )
                else:
                    if catalogue is None:
                        catalogue = catalogue_targets(db)
                    metric, target = resolve_targets(label, catalogue)
            if operator is None and metric not in {"players", "item_score"}:
                raise ValueError(f"Minimum, maximum ou valeur exacte à confirmer : {line}")
            rules.append(
                Condition(
                    metric=metric, op=op, value=number(amount), target=target, text=source_text
                )
            )
        except ValueError as error:
            issues.append(str(error))
    if not rules and card_level is None:
        issues.append("Aucune condition exploitable n'a été lue.")
    if positions and any(
        r.metric == "players" and r.op == "exact" and r.value != len(positions) for r in rules
    ):
        issues.append("Le nombre de cartes demandé ne correspond pas aux emplacements ouverts lus.")
    challenge = None
    if not issues:
        try:
            challenge = Challenge(
                rules_version="dynamic-v1",
                mode="score" if any(r.metric == "item_score" for r in rules) else "squad",
                positions=positions,
                # Sans collectif, la carte n'a pas à jouer à son poste habituel.
                position_mode="any"
                if positions and not any(r.metric == "chemistry" for r in rules)
                else "preferred",
                market=market,
                budget=budget,
                conditions=rules,
                score_progress=progress,
                card_level=card_level,
                card_level_op=card_level_op,
            )
        except ValueError as error:
            issues.append(str(error))
    return {
        "ready": not issues,
        "challenge": challenge.model_dump() if challenge else None,
        "issues": issues,
        "raw_text": text,
    }


def challenge_from_ocr(report, db, *, market, budget, minimum=0.75):
    regions = [r for r in report["regions"] if r["field"] in {"requirements", "slots"}]
    if not regions or any(r["confidence"] < minimum for r in regions):
        return {
            "ready": False,
            "challenge": None,
            "issues": ["Conditions absentes ou lecture incertaine."],
        }
    positions = list(report.get("positions", []))
    if not positions:
        for region in regions:
            if region["field"] == "slots":
                positions.extend(POSITIONS.get(p, p) for p in region["text"].upper().split())
    # Une seule condition peut s'étaler sur plusieurs lignes visuelles.
    text = "\n".join(
        " ".join(r["text"].splitlines()) if r["text"].count(":") == 1 else r["text"]
        for r in regions
        if r["field"] == "requirements"
    )
    return parse_requirements(text, db, positions=positions, market=market, budget=budget)


def edit_distance(expected, actual):
    # Chaque case compte le minimum d'insertions, suppressions ou substitutions.
    previous = list(range(len(actual) + 1))
    for i, left in enumerate(expected, 1):
        current = [i]
        for j, right in enumerate(actual, 1):
            current.append(
                min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (left != right))
            )
        previous = current
    return previous[-1]


def evaluate(reports, references, *, minimum=0.75):
    if not 0 <= minimum <= 1:
        raise ValueError("Le seuil de confiance doit être compris entre 0 et 1.")

    def index(data):
        indexed = {}
        for capture in data if isinstance(data, list) else [data]:
            for region in capture["regions"]:
                key = capture["capture_id"], region["element_id"], region["field"]
                if not all(isinstance(v, str) and v.strip() for v in key) or key in indexed:
                    raise ValueError("Identifiants absents ou région annotée plusieurs fois.")
                if not isinstance(region["text"], str):
                    raise ValueError("Le texte d'une région doit être une chaîne.")
                indexed[key] = region
        return indexed

    def clean(text):
        # Les espaces sont harmonisés ; la casse, les accents et la ponctuation restent évalués.
        return " ".join(unicodedata.normalize("NFC", text).split())

    def summarize(rows):
        characters = sum(len(row["expected"]) for row in rows)
        errors = sum(row["edits"] for row in rows)
        return {
            "fields": len(rows),
            "characters": characters,
            "edits": errors,
            "cer": errors / characters,
            "exact_accuracy": sum(row["exact"] for row in rows) / len(rows),
            "unknown_rate": sum(row["unknown"] for row in rows) / len(rows),
        }

    observed, expected = index(reports), index(references)
    if not expected:
        raise ValueError("Il faut au moins une région annotée pour mesurer l'OCR.")
    details, groups = [], defaultdict(list)
    for key, reference in expected.items():
        truth = clean(reference["text"])
        if not truth:
            raise ValueError("Les régions de référence doivent contenir un texte non vide.")
        prediction = observed.get(key, {"text": "", "confidence": 0})
        text, confidence = clean(prediction["text"]), prediction["confidence"]
        if type(confidence) not in (int, float) or not 0 <= confidence <= 1:
            raise ValueError("Confiance OCR invalide.")
        known = bool(text) and confidence >= minimum
        row = {
            "capture_id": key[0],
            "element_id": key[1],
            "field": key[2],
            "expected": truth,
            "predicted": text,
            "edits": edit_distance(truth, text),
            "exact": known and text == truth,
            "unknown": not known,
        }
        details.append(row)
        groups[key[2]].append(row)
    return {
        "minimum_confidence": minimum,
        "summary": summarize(details),
        "by_field": {field: summarize(rows) for field, rows in groups.items()},
        "missing_regions": len(expected.keys() - observed.keys()),
        "unexpected_regions": len(observed.keys() - expected.keys()),
        "details": details,
    }


def evaluation_demo(folder, *, lang="eng", labels=None):
    """Créer et lire des champs fictifs, sans compte EA ni catalogue externe."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    if labels is None:
        labels = [
            ("card-1", "name", "ALEX EXEMPLE"),
            ("card-1", "rating", "83"),
            ("card-1", "position", "CM"),
            ("card-2", "name", "MINA TEST"),
            ("card-2", "rating", "84"),
            ("card-2", "position", "ST"),
        ]
    image = Image.new("RGB", (800, len(labels) * 70 + 40), "white")
    draw, font = ImageDraw.Draw(image), ImageFont.load_default(size=36)
    regions, references = [], []
    for i, (element_id, field, text) in enumerate(labels):
        y = 20 + i * 70
        draw.text((30, y + 8), text, fill="black", font=font)
        region = {
            "element_id": element_id,
            "field": field,
            "bbox": {"x": 10, "y": y, "width": 750, "height": 60},
        }
        regions.append(region)
        references.append({**region, "text": text})
    path = folder / "ocr_demo.png"
    image.save(path)
    spec = OcrInput(capture_id="synthetic-ocr-demo", regions=regions)
    report = {
        "capture_id": spec.capture_id,
        "regions": read_regions(path, spec, lang=lang),
        "tesseract_version": str(pytesseract.get_tesseract_version()),
        "lang": lang,
    }
    expected = {"capture_id": spec.capture_id, "regions": references}
    for name, data in [
        ("report", report),
        ("expected", expected),
        ("regions", spec.model_dump(mode="json")),
    ]:
        (folder / f"ocr_demo.{name}.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        )
    return report, expected
