"""Perception du terrain et du panneau SBC à partir d'une capture."""

import json
import re
from contextlib import closing
from difflib import SequenceMatcher

import cv2
import numpy as np
from PIL import Image, ImageOps

from sbc_vision.perception.club_vision import box
from sbc_vision.sbc_engine.ocr import POSITIONS, ocr_words
from sbc_vision.sbc_engine.players import BASE_STATS, normalize_name, open_database

POSTS = set(POSITIONS.values()) | {"CF", "LWB", "RWB", "LF", "RF", "CDM", "CAM"}
PANEL = (21, 29, 41)
EMPTY = (48, 49, 47)


def components(mask):
    return cv2.connectedComponentsWithStats(mask.astype("uint8"))[2][1:]


def crop(image, rect):
    x, y, w, h = rect
    return image.crop((round(x), round(y), round(x + w), round(y + h)))


def rect(raw):
    x, y, w, h = raw
    return box(x, y, w, h)


def words(image, lang, *, psm=6, enlarge=2, reverse=True):
    gray = ImageOps.grayscale(image)
    if reverse:
        gray = ImageOps.invert(gray)
    gray = gray.resize((gray.width * enlarge, gray.height * enlarge), Image.Resampling.LANCZOS)
    return ocr_words(gray, lang=lang, scale=enlarge, psm=psm)


def line(image, lang, **kwargs):
    read = words(image, lang, psm=7, **kwargs)
    return " ".join(w["text"] for w in read), min((w["confidence"] for w in read), default=0)


def panel_location(pixels):
    h, w, _ = pixels.shape
    candidates = [
        (int(x), int(y), int(a), int(b))
        for x, y, a, b, _ in components(np.all(pixels == PANEL, axis=2))
        if x > w * 0.55 and 0.10 * h < y < 0.28 * h and a >= w * 0.16 and b > h * 0.55
    ]
    return candidates[0] if len(candidates) == 1 else None


def open_slots(pixels, panel, image, lang):
    px, py, pw, ph = panel
    scale = pw / 350
    results = []
    for x, y, w, h, area in components(np.all(pixels == EMPTY, axis=2)):
        if not (
            x > px * 0.12
            and x + w < px - 12 * scale
            and y > py + 55 * scale
            and y + h < py + ph - 30 * scale
            and 54 * scale < w < 78 * scale
            and 76 * scale < h < 100 * scale
            and area > w * h * 0.42
        ):
            continue
        # L'icône circulaire des cases jouables est plus large que le cadenas.
        icon = pixels[y + round(h * 0.17) : y + round(h * 0.62), x : x + w]
        bright = np.where(np.min(icon, axis=2) > 100)[1]
        if not bright.size or np.ptp(bright) < w * 0.63:
            continue
        label = crop(image, (x + w * 0.16, y + h + 3 * scale, w * 0.68, 14 * scale))
        r, _, b = np.moveaxis(np.asarray(label), 2, 0)
        glyph = Image.fromarray(np.clip(255 - (r.astype(float) - b) * 1.4, 0, 255).astype("uint8"))
        results.append((int(x), int(y), int(w), int(h), glyph))
    if not 1 <= len(results) <= 11:
        return []
    ordered = sorted(results, key=lambda row: (round(row[1] / (15 * scale)), row[0]))
    # Une lecture groupée évite de relancer Tesseract pour chacune des onze cases.
    atlas = Image.new("L", (180, 55 * len(ordered)), 255)
    for i, (*_, glyph) in enumerate(ordered):
        atlas.paste(glyph.resize((126, 42), Image.Resampling.LANCZOS), (16, i * 55 + 2))
    positions = {}
    for word in ocr_words(atlas, lang=lang, scale=1, psm=6, alphabet="GKSTCAMLDRBWF"):
        index = int((word["y"] + word["height"] / 2) / 55)
        label = word["text"].upper()
        if label in POSTS:
            positions[index] = label
    if len(positions) != len(ordered):
        return []
    return [
        {"bbox": rect((x, y, w, h)), "position": positions[i]}
        for i, (x, y, w, h, _) in enumerate(ordered)
    ]


def read_rules(image, pixels, panel, heading, lang):
    x, y, w, h = panel
    scale = w / 350
    start = y + round(heading[-1]["y"] + heading[-1]["height"] + 7 * scale)
    end = min(y + round(338 * scale), y + h)
    # Chaque indicateur circulaire donne une ligne à relire. Une ligne OCR manquée
    # ne doit jamais devenir une contrainte supprimée en silence.
    region = pixels[start:end, x + round(18 * scale) : x + round(51 * scale)]
    mask = np.all(region == (120, 120, 115), axis=2)
    mask |= (region[:, :, 1] > 170) & (region[:, :, 0] < 75)
    centers = sorted(
        start + yy + hh / 2
        for _, yy, ww, hh, area in components(mask)
        if 18 * scale < ww < 29 * scale and 18 * scale < hh < 29 * scale and area > 170 * scale**2
    )
    if not centers:
        return "", ["Aucun indicateur de condition reconnu."]
    lines = []
    for cy in centers:
        field = crop(image, (x + 55 * scale, cy - 13 * scale, w - 67 * scale, 26 * scale))
        text, confidence = line(field, lang)
        if confidence < 0.50 or ":" not in text:
            return "", ["Une ligne des conditions reste illisible."]
        lines.append(text)
    # Recouper le nombre de lignes avec le compteur visible « x/n » du terrain.
    summary = crop(image, (x - w * 1.78, y + 31 * scale, w * 0.32, 28 * scale))
    counter, _ = line(summary, lang)
    values = re.findall(r"\b\d+\s*/\s*(\d+)\b", counter)
    if values and values[0] != str(len(lines)):
        return "", ["Le compteur du terrain et les lignes de conditions divergent."]
    return "\n".join(lines), []


def group_lines(read):
    groups = {}
    for word in read:
        groups.setdefault(word["line"], []).append(word)
    return list(groups.values())


def label(read, phrase, minimum=0.65):
    matches = [
        g
        for g in group_lines(read)
        if normalize_name(" ".join(w["text"] for w in g)) == phrase
        and min(w["confidence"] for w in g) >= minimum
    ]
    return matches[0] if len(matches) == 1 else None


def word_box(group, offset):
    ox, oy = offset
    left = min(w["x"] for w in group)
    top = min(w["y"] for w in group)
    right = max(w["x"] + w["width"] for w in group)
    bottom = max(w["y"] + w["height"] for w in group)
    return box(ox + left, oy + top, right - left, bottom - top)


def result_rows(image, pixels, panel, lang):
    x, y, w, h = panel
    scale = w / 350
    # La bande du + est une zone de couleur continue, distincte de la miniature.
    bands = [
        (bx, by, bw, bh)
        for bx, by, bw, bh, _ in components(np.all(pixels == (32, 44, 61), axis=2))
        if x + 10 * scale < bx < x + 28 * scale
        and by > y + 190 * scale
        and 30 * scale < bw < 43 * scale
        and 112 * scale < bh < 132 * scale
        and by + bh < y + h
    ]
    result = []
    for bx, by, bw, bh in sorted(bands, key=lambda b: b[1]):
        cx, cy = bx + bw / 2, by + bh / 2
        plus = pixels[
            round(cy - 8 * scale) : round(cy + 8 * scale),
            round(cx - 8 * scale) : round(cx + 8 * scale),
        ]
        white = np.min(plus, axis=2) > 200
        length = round(8 * scale)
        if (
            not white.size
            or max(white.sum(0)) < length
            or max(white.sum(1)) < length
            or white.sum() >= plus.shape[0] * plus.shape[1] * 0.55
        ):
            continue  # Une commande grisée (prêt, actif, indisponible) n'est pas une cible.
        name_field = crop(image, (x + 147 * scale, by + 22 * scale, w - 184 * scale, 29 * scale))
        name_words = [
            v for v in words(name_field, lang, psm=7) if any(c.isalpha() for c in v["text"])
        ]
        name = " ".join(v["text"] for v in name_words)
        confidence = sum(v["confidence"] for v in name_words) / max(1, len(name_words))
        stat_field = crop(image, (x + 146 * scale, by + 61 * scale, w - 178 * scale, 36 * scale))
        stat_words = words(stat_field, lang, enlarge=3)
        nums = [
            s["text"]
            for s in sorted(stat_words, key=lambda s: s["x"])
            if re.fullmatch(r"\d{1,2}", s["text"]) and s["confidence"] >= 0.50
        ]
        labels = [
            s["text"].upper()
            for s in sorted(stat_words, key=lambda s: s["x"])
            if s["text"].upper() in BASE_STATS
        ]
        if (
            confidence < 0.25
            or not name
            or len(nums) != 6
            or labels not in (list(BASE_STATS)[:6], list(BASE_STATS)[6:])
        ):
            continue
        result.append(
            {
                "name": name,
                "stats": dict(zip(labels, map(int, nums), strict=True)),
                "add": box(cx - 4 * scale, cy - 4 * scale, 8 * scale, 8 * scale),
                "bbox": box(bx, by, x + w - bx - round(16 * scale), bh),
            }
        )
    return result


def identify_rows(rows, database):
    if not rows or not database:
        return
    with closing(open_database(database)) as db:
        catalogue = [json.loads(r[0]) for r in db.execute("SELECT data FROM cards")]

    def visual_name(value):
        return normalize_name(value.replace("ı", "i"))

    for row in rows:
        visible = visual_name(row["name"])
        row["candidate_ids"] = [
            c["id"]
            for c in catalogue
            if all((c.get("stats") or {}).get(BASE_STATS[k]) == v for k, v in row["stats"].items())
            and any(
                visible == name
                or (
                    min(len(visible), len(name)) >= 5
                    and SequenceMatcher(None, visible, name, autojunk=False).ratio() >= 0.75
                )
                for name in map(visual_name, [c["name"], *c.get("aliases", [])])
            )
        ]


def observe_sbc(capture, lang, database=None):
    image = capture.image.convert("RGB")
    pixels = np.asarray(image)
    panel = panel_location(pixels)
    out = {
        "capture_id": capture.capture_id,
        "image": {"width": image.width, "height": image.height},
        "source": "vision",
        "stage": "unknown",
        "issues": [],
        "controls": {},
        "rows": [],
        "slots": [],
        "title": "",
        "requirements": "",
        "panel": None,
        "heading": None,
    }
    if panel is None:
        out["issues"].append("Le panneau latéral du SBC n'est pas reconnu.")
        return out
    x, y, w, h = panel
    scale = w / 350
    out["panel"] = rect(panel)
    sidebar = crop(image, panel)
    read = words(sidebar, lang, psm=11, enlarge=1 if scale > 1.5 else 2)
    requirements = label(read, "challengerequirements")
    if requirements:
        out["stage"] = "squad"
        title_rect = (x * 0.14, y - 111 * scale, x * 0.59, 44 * scale)
        title, confidence = line(crop(image, title_rect), lang)
        if confidence >= 0.55 and title:
            out["title"] = title
            out["heading"] = rect(title_rect)
        out["requirements"], out["issues"] = read_rules(image, pixels, panel, requirements, lang)
        out["slots"] = open_slots(pixels, panel, image, lang)
        return out
    if label(read, "playerdetails"):
        button = label(read, "addplayer", 0.60)
        if button:
            out["stage"] = "details"
            out["controls"]["add_player"] = word_box(button, (x, y))
        return out
    if not label(read, "clubsearch"):
        out["issues"].append("L'écran de recherche de joueurs n'est pas reconnu.")
        return out
    # Recherche : la touche Recherche est foncée sur un bouton clair.
    footer = (x + w * 0.58, y + h - 65 * scale, w * 0.31, 34 * scale)
    search = ImageOps.grayscale(crop(image, footer)).point(lambda p: 0 if p < 100 else 255)
    button = label(words(search, lang, psm=7, reverse=False), "search")
    if button:
        out["stage"] = "filters"
        out["controls"]["search"] = word_box(button, footer[:2])
        reset = label(read, "reset")
        if reset:
            out["controls"]["reset"] = word_box(reset, (x, y))
        for bx, by, bw, bh, _ in components(np.all(pixels == (14, 20, 27), axis=2)):
            if not (
                x < bx < x + 25 * scale
                and y + 190 * scale < by < y + h - 100 * scale
                and bw > w * 0.70
                and 35 * scale < bh < 55 * scale
            ):
                continue
            field = (bx + 37 * scale, by + 5 * scale, bw - 55 * scale, bh - 10 * scale)
            name, confidence = line(crop(image, field), lang)
            if normalize_name(name) == "typeplayername" and confidence >= 0.65:
                out["controls"]["name"] = rect(field)
        out["controls"]["scroll"] = box(
            x + w * 0.29, y + 205 * scale, w * 0.43, max(10, h - 315 * scale)
        )
    else:
        out["stage"] = "results"
        out["rows"] = result_rows(image, pixels, panel, lang)
        for row in out["rows"]:
            row["candidate_ids"] = []
        identify_rows(out["rows"], database)
        if next_button := label(read, "next"):
            out["controls"]["next"] = word_box(next_button, (x, y))
    return out
