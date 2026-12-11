"""Tester captures → relecture → inventaire → proposition → placement sur le club fictif.

Les corrections et statuts sont les annotations du scénario, appliquées par le test
à travers les champs du popup. Le moteur de vision n'accède jamais à ces annotations.
"""

import argparse
import json
import tempfile
from pathlib import Path
from urllib.request import urlopen

from playwright.sync_api import sync_playwright
from smoke_simulator import API, CHALLENGES, ROOT, SIM, Popup

PITCH_SLOTS = ".ut-squad-slot-view[index]:not(.locked)"
PLACED = PITCH_SLOTS + " [data-simulator-instance-id]"


def get(path):
    with urlopen(API + path, timeout=10) as response:
        return json.load(response)


def choose(popup, label, value):
    popup.js(f"""(() => {{
        const select = document.querySelector('select[aria-label={json.dumps(label)}]');
        if (!select || !Array.from(select.options).some(o => o.value === {json.dumps(str(value))}))
            throw Error('Version ou statut absent');
        select.value = {json.dumps(str(value))};
        select.dispatchEvent(new Event('change', {{bubbles: true}}));
    }})()""")


def find_version(popup, track_id, card_id):
    label = f"Version {track_id}"
    option = (
        f"Boolean(document.querySelector('select[aria-label={json.dumps(label)}] "
        f'option[value="{card_id}"]\'))'
    )
    if not popup.js(option):
        popup.js(f"""(() => {{
            const input = document.querySelector('.vision-search input');
            Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')
                .set.call(input, {json.dumps(str(card_id))});
            input.dispatchEvent(new Event('input', {{ bubbles: true }}));
        }})()""")
        popup.action("Rechercher")
        popup.wait(option)
    choose(popup, label, card_id)


def open_sbc(page, title):
    page.locator("button.icon-sbc").first.click()
    page.get_by_text(title, exact=True).first.click()


def saved_proposal(popup):
    # Le rapport de session est celui qui sera réellement repris et utilisé pour le placement.
    key = json.dumps(f"sbc-proposal:simulator:{API}")
    popup.js(f"chrome.storage.session.get({key}).then(r => {{ window.testProposal = r[{key}]; }})")
    popup.wait("Boolean(window.testProposal)")
    return popup.js("window.testProposal.prepared")


def pitch_plan(page, proposal):
    # Oracle du test uniquement. Le contrôleur de l’extension ne voit pas cette structure.
    indices = page.evaluate(
        """slots => slots.map(({ bbox: b }) => document.elementFromPoint(
            b.x + b.width / 2, b.y + b.height / 2
        )?.closest('.ut-squad-slot-view[index]:not(.locked)')?.getAttribute('index'))""",
        proposal["vision"]["slots"],
    )
    assert None not in indices and len(set(indices)) == len(indices), indices
    return {indices[c["slot"]]: c["card_id"] for c in proposal["placement"]["cards"]}


def assert_preview(popup, proposal, title, count):
    report = proposal["report"]
    assert report["verification"]["valid"] and len(report["solution"]["assignments"]) == count
    assert proposal["board"]["title"] == title
    assert proposal["board"]["requirements"] and len(proposal["vision"]["slots"]) == count
    preview = popup.js("document.querySelector('.quick-proposal').textContent")
    assert title in preview
    for card in report["selected_candidates"]:
        assert card["name"] in preview, card["name"]
    assert popup.js("Boolean(document.querySelector('.quick-proposal .stadium-costs'))")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--reuse-scan", action="store_true", help="Relire le dernier scan non confirmé."
    )
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    if get("/api/v1/capabilities").get("simulator") is not True:
        raise RuntimeError("Ce test exige l'API fictive sur le port 8027.")
    items = json.loads((ROOT / "simulator/catalogue.json").read_text())["items"]
    result = {"simulation": SIM, "review_source": "synthetic_test_annotations", "checks": {}}
    before = get("/api/v1/sbc/workspace")
    assert before["mode"] == "demo" and not before["items"], "Utiliser une base fictive neuve."
    with tempfile.TemporaryDirectory() as profile, sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            profile,
            executable_path=args.chrome,
            headless=True,
            channel="chromium",
            ignore_default_args=["--disable-extensions"],
            args=["--enable-unsafe-extension-debugging"],
            viewport={"width": 1512, "height": 861},
            device_scale_factor=1,
        )
        try:
            page = context.pages[0]
            page.goto(SIM)
            page.locator("button.icon-club").first.click()
            page.locator(".players-tile").click()
            popup = Popup(context, page)
            popup.select("Simulateur local")
            if not args.reuse_scan:
                popup.select("Vision + OCR uniquement")
                print(popup.action("Scanner mon club"), flush=True)
            popup.wait("document.querySelectorAll('[data-track-id]').length === 43", seconds=30)
            report = get("/api/v1/sbc/vision-scan")
            assert report["tracking"]["complete"] and not report["inventory_updated"]
            assert get("/api/v1/sbc/workspace")["revision"] == before["revision"]
            tracks = report["tracking"]["tracks"]
            assert len(tracks) == len(items) == 43
            pending = next((t for t in tracks if not t["candidate_ids"]), tracks[0])
            popup.js(f"""Array.from(document.querySelectorAll('button'))
                .find(b => b.closest('li')?.dataset.trackId === {json.dumps(pending["id"])}
                    && b.textContent.trim() === 'Comparer la carte')?.click()""")
            popup.wait("Boolean(document.querySelector('.vision-choice-list img')?.naturalWidth)")
            corrections = 0
            for i, (track, item) in enumerate(zip(tracks, items, strict=True)):
                # Comparaison avec les annotations, exclusivement dans ce test fictif.
                assert not track["candidate_ids"] or track["candidate_ids"] == [item["card_id"]]
                if not track["candidate_ids"]:
                    find_version(popup, track["id"], item["card_id"])
                    corrections += 1
                status = "loan" if item["loan"] else "active" if item["active"] else "available"
                choose(popup, f"Statut {track['id']}", status)
                if i == 16:
                    popup.wait(
                        "document.querySelector('select[aria-label=\"Statut vision-17\"]')"
                        "?.value === 'available'"
                    )
                    page.wait_for_timeout(300)
                    popup.js("setTimeout(() => window.close(), 0)")
                    page.wait_for_timeout(200)
                    popup = Popup(context, page)
                    popup.wait(
                        "document.querySelector('select[aria-label=\"Statut vision-17\"]')"
                        "?.value === 'available'"
                    )
            popup.js("document.querySelector('.vision-inventory').scrollIntoView()")
            page.wait_for_timeout(200)
            popup.screenshot(args.output / "relecture.png")
            checkbox = "document.querySelector('.vision-confirm input')"
            popup.js(f"{checkbox}.click()")
            popup.action("Enregistrer l’inventaire confirmé")
            popup.wait("document.body.innerText.includes('Inventaire confirmé : 42 cartes')")
            inventory = get("/api/v1/sbc/workspace")
            assert len(inventory["items"]) == 42
            assert sum(c["protected"] for c in inventory["items"]) == 2
            assert all(c["key"].startswith("club:vision:") for c in inventory["items"])
            assert sum(c["card_id"] == 920022 for c in inventory["items"]) == 2
            assert get("/api/v1/sbc/vision-scan")["confirmation"]["loans"] == 1
            result["checks"]["inventory"] = {
                "observed": len(tracks),
                "captures": report["captures"],
                "cards": 42,
                "protected": 2,
                "loans": 1,
                "manual_corrections": corrections,
                "draft_restored_after_popup_close": True,
            }
            print("Inventaire visuel confirmé : 42 cartes, 2 protégées, 1 prêt exclu.", flush=True)
            titles = list(CHALLENGES)
            open_sbc(page, titles[0])
            popup.action("Calculer la composition")
            assert_preview(popup, saved_proposal(popup), titles[0], 1)
            open_sbc(page, titles[1])
            page.evaluate("""() => {
                window.testPlacementClicks = 0;
                document.addEventListener('click', () => window.testPlacementClicks++, true);
            }""")
            stale = popup.action("Placer cette équipe")
            assert "ont changé" in stale and page.evaluate("window.testPlacementClicks") == 0, stale
            assert page.locator(PLACED).count() == 0
            result["checks"]["changed_challenge"] = {"clicks": 0, "message": stale}
            versions = {item["id"]: item["card_id"] for item in items}
            for challenge, count in CHALLENGES.items():
                open_sbc(page, challenge)
                popup.action("Calculer la composition")
                proposal = saved_proposal(popup)
                assert_preview(popup, proposal, challenge, count)
                expected = pitch_plan(page, proposal)
                assert page.locator(PLACED).count() == 0
                popup.js("document.querySelector('.quick-proposal').scrollIntoView()")
                page.wait_for_timeout(100)
                popup.screenshot(args.output / f"apercu-{count}.png")
                popup.js("setTimeout(() => window.close(), 0)")
                page.wait_for_timeout(200)
                popup = Popup(context, page)
                popup.wait("document.body.innerText.includes('Proposition retrouvée')")
                assert saved_proposal(popup) == proposal
                status = popup.action("Placer cette équipe")
                placed = page.locator(PLACED).evaluate_all(
                    """cards => Object.fromEntries(cards.map(c => [
                        c.closest('.ut-squad-slot-view').getAttribute('index'),
                        c.dataset.simulatorInstanceId
                    ]))"""
                )
                actual = {slot: versions[item] for slot, item in placed.items()}
                assert actual == expected and len(actual) == count, (expected, actual, status)
                assert page.locator("button.actionTab").is_enabled(), status
                assert f"{count} joueur" in status, status
                page.screenshot(path=args.output / f"sbc-{count}.png")
                result["checks"][challenge] = {
                    "placed": len(actual),
                    "versions_by_slot": actual,
                    "conditions_met": True,
                    "approval_required": True,
                    "inventory_source": "vision",
                }
                print(challenge, status, flush=True)
        finally:
            (args.output / "rapport.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n"
            )
            context.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
