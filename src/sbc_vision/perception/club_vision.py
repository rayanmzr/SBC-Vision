"""Observation du club à partir des pixels uniquement, sans navigateur ni HTML."""

import hashlib
from collections import defaultdict
from io import BytesIO

import cv2
import numpy as np
from PIL import ImageOps

from sbc_vision.contracts.ocr import OcrAnalysisRequest, VisionFrame
from sbc_vision.perception.club_grid import club_grid
from sbc_vision.sbc_engine.ocr import ocr_words
from sbc_vision.sbc_engine.players import BASE_STATS, normalize_name


def box(x, y, width, height):
    return {
        "x": round(x),
        "y": round(y),
        "width": max(1, round(width)),
        "height": max(1, round(height)),
    }


def row_detector(predictions, miniature):
    return (
        "yolo"
        if any(
            kind == "card"
            and score >= 0.61
            and abs(bounds[0] - miniature["x"]) < miniature["width"] * 0.4
            and abs(bounds[1] - miniature["y"]) < miniature["height"] * 0.4
            for kind, bounds, score in predictions
        )
        else "opencv-ocr"
    )


def name_region(image, bounds):
    """Écarter le pictogramme rond accolé au nom à partir de ses pixels clairs."""
    x, y, width, height = bounds
    crop = np.asarray(image.crop((x, y, x + width, y + height)).convert("L"))
    _, _, components, _ = cv2.connectedComponentsWithStats((crop > 200).astype("uint8"))
    letters = [c for c in components[1:] if c[4] > 8 and c[3] >= height * 0.25]
    if letters:
        typical = np.median([c[3] for c in letters])
        rightmost = max(c[0] + c[2] for c in letters)
        icons = [
            c
            for c in letters
            if c[0] > width * 0.15
            and c[3] > max(typical * 1.35, height * 0.65)
            and c[0] + c[2] >= rightmost - height * 0.15
            and 0.8 < c[2] / c[3] < 1.2
        ]
        if icons:
            width = min(c[0] for c in icons)
    return box(x, y, width, height)


def observe_club(capture, detector, reader, database):
    """Les lignes OCR ancrent les régions ; YOLO ou OpenCV corroborent les miniatures."""
    image = capture.image
    width, height = image.size
    # Conserver les caractères natifs d'une capture Retina plutôt que les réduire en CSS.
    scale = min(1, 3024 / width)
    gray = ImageOps.grayscale(image)
    words = ocr_words(
        gray.resize((round(width * scale), round(height * scale))),
        lang=reader.language,
        scale=scale,
    )
    lines = defaultdict(list)
    for word in words:
        lines[word["line"]].append(word)
    headings = [
        normalize_name(" ".join(w["text"] for w in line))
        for line in lines.values()
        if min(w["y"] for w in line) < height * 0.17 and min(w["x"] for w in line) > width * 0.06
    ]
    scene = (
        "players"
        if any("clubplayers" in h for h in headings)
        else "club"
        if "club" in headings
        else "other"
    )
    controls = {}
    for word in words:
        label = normalize_name(word["text"])
        if label == "club":
            # Le libellé inactif est moins contrasté que les autres commandes.
            if (
                word["x"] < width * 0.075
                and word["y"] > height * 0.22
                and word["confidence"] >= 0.75
            ):
                controls[label] = box(word["x"], word["y"], word["width"], word["height"])
        elif word["confidence"] >= 0.8 and (
            (
                label in {"previous", "next"}
                and word["y"] > height * 0.75
                and word["x"] < width * 0.7
            )
            or (
                label == "players"
                and scene == "club"
                and width * 0.12 < word["x"] < width * 0.55
                and height * 0.12 < word["y"] < height * 0.46
            )
        ):
            controls[label] = box(word["x"], word["y"], word["width"], word["height"])
    # Relire uniquement la zone du bouton attendu si l'OCR global ne le trouve pas.
    target, bounds = (
        ("players", (0.12, 0.12, 0.55, 0.46))
        if scene == "club"
        else ("club", (0, 0.22, 0.075, 0.94))
    )
    if scene != "players" and target not in controls:
        left, top, right, bottom = (
            round(bounds[0] * width),
            round(bounds[1] * height),
            round(bounds[2] * width),
            round(bounds[3] * height),
        )
        crop = gray.crop((left, top, right, bottom))
        crop = crop.point(lambda value: 0 if value > (225 if target == "players" else 140) else 255)
        focused = ocr_words(
            crop.resize((crop.width * 2, crop.height * 2)),
            lang=reader.language,
            scale=2,
            x=left,
            y=top,
        )
        match = next(
            (w for w in focused if normalize_name(w["text"]) == target and w["confidence"] >= 0.8),
            None,
        )
        if match:
            controls[target] = box(match["x"], match["y"], match["width"], match["height"])
    area = (
        box(width * 0.14, height * 0.24, width * 0.55, height * 0.64)
        if scene == "players"
        else None
    )
    # Le hachage de la liste ignore l'horloge et les autres zones de l'écran.
    crop = (
        image.crop((area["x"], area["y"], area["x"] + area["width"], area["y"] + area["height"]))
        if area
        else image
    )
    fingerprint = hashlib.sha256(np.asarray(crop.resize((64, 96)).convert("L")) // 16).hexdigest()
    rows, regions = [], []
    pixels = np.asarray(image)
    grid = club_grid(pixels) if area and width >= 480 else []
    predictions = detector.detect(pixels) if area else []
    for index, left, top, band in grid:
        miniature = box(left + band * 0.135, top + band * 0.14, band * 0.54, band * 0.75)
        name_x = left + band * 0.77
        fields = {
            "name": box(name_x, top + band * 0.18, min(band * 3.2, width - name_x), band * 0.23),
            "rating": box(left + band * 0.146, top + band * 0.245, band * 0.188, band * 0.128),
            "position": box(left + band * 0.14, top + band * 0.373, band * 0.22, band * 0.095),
            "stats": box(name_x - 2, top + band * 0.487, band * 1.43, band * 0.28),
        }
        identifier = f"vision-row-{index}"
        rows.append(
            {
                "element_id": identifier,
                "bbox": miniature,
                "detector": row_detector(predictions, miniature),
                "list_index": index,
            }
        )
        regions.extend(
            {"element_id": identifier, "field": field, "bbox": value}
            for field, value in fields.items()
        )
    if area and not grid:
        stats = [
            w
            for w in words
            if w["text"].upper() in BASE_STATS
            and width * 0.18 < w["x"] < width * 0.68
            and height * 0.24 < w["y"] < height * 0.87
        ]
        groups = []
        for word in sorted(stats, key=lambda w: w["y"]):
            group = next((g for g in groups if abs(g[0]["y"] - word["y"]) < height * 0.008), None)
            if group is None:
                groups.append([word])
            else:
                group.append(word)
        for group in groups:
            group.sort(key=lambda w: w["x"])
            labels = [w["text"].upper() for w in group]
            if labels not in [list(BASE_STATS)[:6], list(BASE_STATS)[6:]]:
                continue
            left, top = group[0]["x"], min(w["y"] for w in group)
            span = group[-1]["x"] + group[-1]["width"] - left
            cw, ch = span / 2.30, span / 2.30 / 0.70
            miniature = box(left - 1.16 * cw, top - 0.45 * ch, cw, ch)
            if miniature["y"] < area["y"] or miniature["y"] + ch > area["y"] + area["height"]:
                continue  # Une ligne coupée doit être relue après défilement.
            identifier = f"vision-row-{len(rows)}"
            edges = cv2.Canny(
                np.asarray(
                    image.crop(
                        (miniature["x"], miniature["y"], miniature["x"] + cw, miniature["y"] + ch)
                    ).convert("L")
                ),
                40,
                120,
            )
            if np.count_nonzero(edges) < edges.size * 0.01:
                continue
            rows.append(
                {
                    "element_id": identifier,
                    "bbox": miniature,
                    "detector": row_detector(predictions, miniature),
                }
            )
            fields = {
                "name": name_region(
                    image, (round(left), round(top - 0.45 * ch), round(cw * 3), round(ch * 0.28))
                ),
                "rating": box(
                    miniature["x"] + 0.03 * cw, miniature["y"] + 0.12 * ch, cw * 0.29, ch * 0.15
                ),
                "position": box(
                    miniature["x"] + cw * 0.04, miniature["y"] + 0.25 * ch, cw * 0.28, ch * 0.12
                ),
                "stats": box(left - 3, top - 4, span + 9, ch * 0.39),
            }
            regions.extend(
                {"element_id": identifier, "field": field, "bbox": value}
                for field, value in fields.items()
            )
    ocr = None
    data = BytesIO()
    image.save(data, format="PNG")
    if regions:
        specification = OcrAnalysisRequest(
            image={"width": width, "height": height},
            specification={"capture_id": capture.capture_id, "regions": regions},
        )
        ocr = reader.analyze(
            data.getvalue(), specification, database, words=words, club_vision=True
        )
        ocr.region_source, ocr.automatic_detection = "detected", True
    frame = VisionFrame(
        capture_id=capture.capture_id,
        image={"width": width, "height": height},
        model_name=f"{detector.name}+club-opencv-ocr",
        image_sha256=hashlib.sha256(data.getvalue()).hexdigest(),
        screen_hash=fingerprint,
        scene=scene,
        list_bbox=area,
        controls=controls,
        rows=rows,
        ocr=ocr,
    )
    if database:
        # Preuves privées locales : image exacte, régions et textes OCR, sans état du navigateur.
        directory = database.parent / "vision_proof"
        directory.mkdir(parents=True, exist_ok=True)
        key = hashlib.sha256(capture.capture_id.encode()).hexdigest()
        (directory / f"{key}.png").write_bytes(data.getvalue())
        (directory / f"{key}.json").write_text(frame.model_dump_json(indent=2))
    return frame
