"""Jouer le parcours du popup Chrome sur le simulateur et son inventaire fictif."""

import argparse
import base64
import json
import re
import tempfile
import time
from pathlib import Path
from urllib.request import urlopen

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
SIM = "http://127.0.0.1:4317/"
API = "http://127.0.0.1:8027"
CHALLENGES = {"Daily Login Upgrade": 1, "2x 80+ Upgrade": 5, "10x 82+ Upgrade": 11}


class Popup:
    """Extension chargée par Chrome, ouverte comme si l'utilisateur appuyait sur son icône."""

    def __init__(self, context, page):
        self.page = page
        self.session = context.browser.new_browser_cdp_session()
        extension = next(
            (
                e
                for e in self.session.send("Extensions.getExtensions")["extensions"]
                if e["path"] == str(ROOT / "frontend/dist")
            ),
            None,
        )
        if extension is None:
            extension = self.session.send(
                "Extensions.loadUnpacked", {"path": str(ROOT / "frontend/dist")}
            )
        tab = next(t for t in self.targets() if t["type"] == "tab" and t["url"] == SIM)
        self.session.send(
            "Extensions.triggerAction", {"id": extension["id"], "targetId": tab["targetId"]}
        )
        prefix = f"chrome-extension://{extension['id']}/"
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if target := next((t for t in self.targets() if t["url"].startswith(prefix)), None):
                break
            page.wait_for_timeout(50)
        else:
            raise RuntimeError("Le popup Chrome ne s'est pas ouvert.")
        self.child = self.session.send("Target.attachToTarget", {"targetId": target["targetId"]})[
            "sessionId"
        ]
        self.seq = 0
        self.replies = {}
        self.session.on("Target.receivedMessageFromTarget", self.on_message)
        self.wait("document.querySelector('button') !== null")

    def targets(self):
        return self.session.send("Target.getTargets", {"filter": [{}]})["targetInfos"]

    def on_message(self, event):
        if event["sessionId"] == self.child:
            message = json.loads(event["message"])
            if "id" in message:
                self.replies[message["id"]] = message

    def request(self, method, params):
        self.seq += 1
        self.session.send(
            "Target.sendMessageToTarget",
            {
                "sessionId": self.child,
                "message": json.dumps(
                    {
                        "id": self.seq,
                        "method": method,
                        "params": params,
                    }
                ),
            },
        )
        deadline = time.monotonic() + 8
        while self.seq not in self.replies:
            if time.monotonic() >= deadline:
                raise RuntimeError("Le popup ne répond plus.")
            self.page.wait_for_timeout(30)
        reply = self.replies.pop(self.seq)
        result = reply.get("result", {})
        if "error" in reply or "exceptionDetails" in result:
            raise RuntimeError(str(reply))
        return result

    def js(self, expression):
        result = self.request("Runtime.evaluate", {"expression": expression, "returnByValue": True})
        return result["result"].get("value")

    def screenshot(self, path):
        # Le popup Chrome ne peint pas toujours les zones hors de sa fenêtre native.
        # Capturer son viewport évite de répéter les tuiles du compositeur.
        data = self.request("Page.captureScreenshot", {"format": "png"})["data"]
        path.write_bytes(base64.b64decode(data))

    def wait(self, expression, seconds=10):
        deadline = time.monotonic() + seconds
        while not self.js(expression):
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    "Délai du popup dépassé. " + str(self.js("document.body.innerText"))
                )
            self.page.wait_for_timeout(200)

    def select(self, option_text):
        label = json.dumps(option_text)
        self.js(f"""(() => {{
            const options = Array.from(document.querySelectorAll('option'));
            const option = options.find(o => o.text.trim() === {label});
            if (!option) throw Error('Option absente');
            option.parentElement.value = option.value;
            option.parentElement.dispatchEvent(new Event('change', {{bubbles:true}}));
        }})()""")

    def action(self, label):
        button = (
            "Array.from(document.querySelectorAll('button'))"
            f".find(b => b.textContent.trim() === {json.dumps(label)})"
        )
        self.wait(f"Boolean(({button}) && !({button}).disabled)")
        self.js(f"({button}).click()")
        self.wait(
            "!Array.from(document.querySelectorAll('button'))"
            ".some(b => b.textContent.trim() === 'Arrêter')",
            seconds=240,
        )
        return self.js("document.querySelector('[role=status]').innerText")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--chrome", help="Exécutable Chrome for Testing, sinon Chromium de Playwright."
    )
    parser.add_argument(
        "--output", type=Path, help="Dossier de destination des captures et du rapport."
    )
    parser.add_argument(
        "--vision", action="store_true", help="Tester aussi le scan par captures uniquement."
    )
    args = parser.parse_args()
    with urlopen(API + "/api/v1/sbc/workspace", timeout=5) as response:
        workspace = json.load(response)
    with urlopen(API + "/api/v1/capabilities", timeout=5) as response:
        capabilities = json.load(response)
    if workspace.get("mode") != "demo" or capabilities.get("simulator") is not True:
        raise RuntimeError("Ouvrir une API de simulation fictive sur le port 8027.")
    if args.output:
        args.output.mkdir(parents=True, exist_ok=True)
    report = {"simulation": SIM, "checks": {}}
    with tempfile.TemporaryDirectory() as profile, sync_playwright() as playwright:
        context = playwright.chromium.launch_persistent_context(
            profile,
            executable_path=args.chrome,
            channel="chromium",
            headless=True,
            ignore_default_args=["--disable-extensions"],
            args=["--enable-unsafe-extension-debugging"],
            viewport={"width": 1512, "height": 861},
            device_scale_factor=1,
        )
        try:
            page = context.pages[0]
            page.goto(SIM)
            page.locator(".icon-club").first.wait_for()
            # Partir volontairement d’un résultat filtré pour tester le scan exhaustif.
            page.locator("button.icon-club").first.click()
            page.locator(".players-tile").click()
            page.locator("button").filter(has_text=re.compile("^Search$")).first.click()
            page.locator('input[placeholder="Type Player Name"]').fill("Lou")
            page.locator("button").filter(has_text=re.compile("^Search$")).first.click()
            if page.locator("ul.paginated > li.listFUTItem").count() != 1:
                raise RuntimeError("La recherche de départ doit être filtrée.")
            popup = Popup(context, page)
            popup.select("Simulateur local")
            status = popup.action("Scanner mon club")
            print(status, flush=True)
            if "enregistr" not in status:
                raise RuntimeError(status)
            with urlopen(API + "/api/v1/sbc/workspace", timeout=5) as response:
                inventory = json.load(response)
            if len(inventory["items"]) != 42:
                raise RuntimeError("Le scan doit retrouver 42 exemplaires identifiés.")
            report["checks"]["scan"] = status
            report["checks"]["filters_reset"] = True
            if args.vision:
                page.locator("button.icon-club").first.click()
                page.locator(".players-tile").click()
                page.get_by_text("My Club Players", exact=True).first.wait_for()
                popup.select("Vision + OCR uniquement")
                status = popup.action("Scanner mon club")
                print(status, flush=True)
                if "captures" not in status or not (
                    "lectures OCR uniques sauvegardées" in status
                    or "Parcours visuel terminé" in status
                ):
                    raise RuntimeError(status)
                report["checks"]["vision"] = status
            for challenge, count in CHALLENGES.items():
                page.locator("button.icon-sbc").first.click()
                page.get_by_text(challenge, exact=True).first.click()
                status = popup.action("Calculer la composition")
                before = page.locator(
                    ".ut-squad-slot-view[index]:not(.locked) .player.item:not(.empty)"
                ).count()
                if before:
                    raise RuntimeError("Le calcul seul a déplacé des cartes.")
                if args.output:
                    popup.js("document.querySelector('.quick-proposal').scrollIntoView()")
                    page.wait_for_timeout(200)
                    popup.screenshot(args.output / f"proposition-{count}.png")
                # Fermer puis rouvrir le véritable popup pour vérifier la reprise du rapport.
                popup.js("setTimeout(() => window.close(), 0)")
                page.wait_for_timeout(200)
                popup = Popup(context, page)
                popup.wait("document.body.innerText.includes('Proposition retrouvée')")
                status = popup.action("Placer cette équipe")
                print(challenge, status, flush=True)
                slots = page.locator(".ut-squad-slot-view[index]:not(.locked)").evaluate_all(
                    """slots => slots.filter(s => Number(s.getAttribute('index')) <= 10 &&
                    s.querySelector('.player.item:not(.empty)')).length"""
                )
                submit = page.locator("button.actionTab")
                if slots != count or f"{count} joueur" not in status or not submit.is_enabled():
                    raise RuntimeError(f"{challenge}, {slots}/{count} cases occupées. {status}")
                if args.output:
                    page.screenshot(path=args.output / f"sbc-{count}.png")
                report["checks"][challenge] = {
                    "placed": slots,
                    "conditions_met": True,
                    "approval_required": True,
                    "restored_after_popup_close": True,
                    "popup": status,
                }
        finally:
            context.close()
    if args.output:
        (args.output / "rapport.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
