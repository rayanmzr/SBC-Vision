"""Mesurer la lecture des pixels sur le club fictif, avec annotations de contrôle séparées."""

import argparse
import hashlib
import json
import subprocess
import time
from collections import Counter
from pathlib import Path

from PIL import Image, ImageDraw

from sbc_vision.perception.ocr_regions import RegionOcrReader
from sbc_vision.perception.pipeline import Capture, DetectorPipeline
from sbc_vision.sbc_engine.players import normalize_name

ROOT = Path(__file__).resolve().parents[1]


def capture_dataset(directory, chrome, pixel_ratio):
    # Le DOM fournit la vérité terrain de ce banc d'essai. L'inférence reçoit seulement le PNG.
    from playwright.sync_api import sync_playwright

    directory.mkdir(parents=True, exist_ok=True)
    frames = []
    catalogue = json.loads((ROOT / "simulator/catalogue.json").read_text())["items"]
    by_id = {c["id"]: c["card_id"] for c in catalogue}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome)
        page = browser.new_page(
            viewport={"width": 1512, "height": 861}, device_scale_factor=pixel_ratio
        )
        page.goto("http://127.0.0.1:4317/")
        page.locator("button.icon-club").first.click()
        page.locator(".players-tile").click()
        for number in range(1, 4):
            area = page.locator("ul.paginated")
            stops = area.evaluate("""
                e => {
                    const max = e.scrollHeight - e.clientHeight;
                    const step = Math.floor(e.clientHeight * 0.55);
                    const positions = Array.from(
                        {length:Math.ceil(max / step)}, (_, i) => i * step
                    );
                    return Array.from(new Set([...positions, max]));
                }
            """)
            for index, top in enumerate(stops):
                area.evaluate("(e, y) => e.scrollTop=y", top)
                page.wait_for_timeout(250)
                expected = page.locator("ul.paginated > li.listFUTItem").evaluate_all("""
                    rows => rows.flatMap(row => {
                        const b = row.getBoundingClientRect();
                        const clip = row.parentElement.getBoundingClientRect();
                        if (b.top < Math.max(0, clip.top) ||
                            b.bottom > Math.min(innerHeight, clip.bottom)) return [];
                        const text = s => row.querySelector(s)?.textContent.trim();
                        const stats = Array.from(
                            row.querySelectorAll('.player-stats-data-component li')
                        ).map(li => [
                            li.querySelector('.label').textContent.trim(),
                            Number(li.querySelector('.value').textContent)
                        ]);
                        return [{
                            instance:row.dataset.playerId, name:text('.entityContainer > .name'),
                            rating:Number(text('.rating')), position:text('.position'),
                            stats:Object.fromEntries(stats),
                            bbox:{x:b.x, y:b.y, width:b.width, height:b.height}
                        }];
                    })
                """)
                for item in expected:
                    item["card_id"] = by_id[item["instance"]]
                    item["bbox"] = {k: v * pixel_ratio for k, v in item["bbox"].items()}
                filename = f"page-{number}-{index}.png"
                page.screenshot(path=directory / filename)
                frames.append(
                    {
                        "file": filename,
                        "page": number,
                        "split": "calibration" if number == 1 else "controle",
                        "scroll": top,
                        "expected": expected,
                    }
                )
            if number < 3:
                page.locator("button.pagination.next").click()
        browser.close()
    manifest = {"source": "synthetic-simulator", "inference_input": "pixels-only", "frames": frames}
    (directory / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2))


def evaluate(directory, model, database, overlays=None):
    pipeline = DetectorPipeline(f"yolo:{model}", reader=RegionOcrReader(), database=database)
    manifest = json.loads((directory / "manifest.json").read_text())
    summaries, details = {}, []
    unique = {}
    if overlays:
        overlays.mkdir(parents=True, exist_ok=True)
    for frame in manifest["frames"]:
        started = time.monotonic()
        with Image.open(directory / frame["file"]) as image:
            result = pipeline._club(Capture(frame["file"], image.convert("RGB")))
        elapsed = time.monotonic() - started
        counts = summaries.setdefault(frame["split"], Counter())
        counts["visible"] += len(frame["expected"])
        counts["detected"] += len(result.rows)
        cards = {c.element_id: c for c in result.ocr.cards} if result.ocr else {}
        ids = unique.setdefault(frame["split"], {"visible": set(), "identified": set()})
        ids["visible"].update(e["instance"] for e in frame["expected"])
        overlay = Image.open(directory / frame["file"]).convert("RGB")
        draw = ImageDraw.Draw(overlay)
        matched = set()
        readings = []
        for row in result.rows:
            center_y = row.bbox.y + row.bbox.height / 2
            expected = next(
                (
                    e
                    for e in frame["expected"]
                    if e["bbox"]["y"] <= center_y < e["bbox"]["y"] + e["bbox"]["height"]
                ),
                None,
            )
            card = cards.get(row.element_id)
            reading = card.reading if card else None
            item = {
                "row": row.element_id,
                "issues": card.issues if card else ["OCR absent"],
                "reading": reading.model_dump() if reading else None,
                "expected": expected["instance"] if expected else None,
            }
            if expected and expected["instance"] not in matched:
                matched.add(expected["instance"])
                counts["localized"] += 1
                fields = {
                    "name": bool(
                        reading and normalize_name(reading.name) == normalize_name(expected["name"])
                    ),
                    "rating": bool(reading and reading.rating == expected["rating"]),
                    "position": bool(reading and reading.position == expected["position"]),
                    "stats": bool(reading and reading.stats == expected["stats"]),
                }
                counts.update(k for k, passed in fields.items() if passed)
                if all(fields.values()) and card and not card.issues:
                    counts["complete"] += 1
                if card and not card.issues and len(card.candidate_ids) == 1:
                    counts[
                        "identified"
                        if card.candidate_ids == [expected["card_id"]]
                        else "wrong_identity"
                    ] += 1
                    if card.candidate_ids == [expected["card_id"]]:
                        ids["identified"].add(expected["instance"])
                item["correct"] = fields
            item["candidate_ids"] = card.candidate_ids if card else []
            readings.append(item)
            if overlays:
                valid = card and not card.issues and len(card.candidate_ids) == 1
                color = "#9aff54" if valid else "#ffbe42"
                b = row.bbox
                draw.rectangle((b.x, b.y, b.x + b.width, b.y + b.height), outline=color, width=3)
                label = f"{reading.name} {reading.rating}" if reading else "A relire"
                draw.text((b.x + b.width + 5, b.y), label, fill=color)
        if overlays:
            overlay.save(overlays / frame["file"])
        details.append({"file": frame["file"], "seconds": round(elapsed, 3), "readings": readings})
        print(
            frame["file"], len(frame["expected"]), len(result.rows), round(elapsed, 2), flush=True
        )
    for split, values in unique.items():
        summaries[split]["unique_visible"] = len(values["visible"])
        summaries[split]["unique_identified"] = len(values["identified"])
    return {
        "source": manifest["source"],
        "summaries": summaries,
        "frames": details,
        "manifest_sha256": hashlib.sha256((directory / "manifest.json").read_bytes()).hexdigest(),
        "model_sha256": hashlib.sha256(model.read_bytes()).hexdigest(),
        "tesseract": pipeline.reader.engine_version,
        "images_sha256": {
            f["file"]: hashlib.sha256((directory / f["file"]).read_bytes()).hexdigest()
            for f in manifest["frames"]
        },
        "meaning": "Les compteurs visible/identified portent sur des apparitions entre captures. "
        "unique_* distingue les exemplaires annotés. Les pages 2 et 3 contrôlent "
        "les réglages de la page 1 dans ce même simulateur.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--directory", type=Path, default=ROOT / "data/processed/vision_club_benchmark"
    )
    parser.add_argument("--capture", action="store_true")
    parser.add_argument(
        "--baseline-ref", help="Comparer avec les deux modules OCR/club du commit indiqué."
    )
    parser.add_argument("--overlays", type=Path)
    parser.add_argument("--chrome")
    parser.add_argument("--pixel-ratio", type=int, choices=[1, 2], default=1)
    parser.add_argument(
        "--model", type=Path, default=ROOT / "models/releases/modeles-v1/yolo26s-easysbc-ft-s0.onnx"
    )
    parser.add_argument(
        "--database", type=Path, default=ROOT / "data/processed/simulator/simulator.sqlite3"
    )
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if args.capture:
        capture_dataset(args.directory, args.chrome, args.pixel_ratio)
    if args.baseline_ref:
        from sbc_vision.perception import club_vision
        from sbc_vision.sbc_engine import ocr

        for module in (ocr, club_vision):
            path = Path(module.__file__).relative_to(ROOT)
            source = subprocess.check_output(
                ["git", "show", f"{args.baseline_ref}:{path}"], cwd=ROOT
            )
            exec(compile(source, str(path), "exec"), module.__dict__)
    report = evaluate(args.directory, args.model, args.database, args.overlays)
    report["baseline_ref"] = args.baseline_ref
    sources = [
        "src/sbc_vision/sbc_engine/ocr.py",
        "src/sbc_vision/perception/club_vision.py",
    ]
    report["code_sha256"] = {
        file: hashlib.sha256(
            subprocess.check_output(["git", "show", f"{args.baseline_ref}:{file}"], cwd=ROOT)
            if args.baseline_ref
            else (ROOT / file).read_bytes()
        ).hexdigest()
        for file in sources
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(report["summaries"], indent=2))


if __name__ == "__main__":
    main()
