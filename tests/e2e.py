"""Uses the real page in Chrome on a folder made for the test. Run: python tests/e2e.py"""

import json
import os
import subprocess
import sys
import tempfile
import time
import zipfile
from importlib.util import find_spec
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).parent))
from test_criba import blob, put, scene
from test_deep import FILES, movie, paper
from test_reader import TEXT, docx, pdf

SHOTS = os.environ.get("SHOTS")
SCANS = find_spec("legible") is not None
LEASE = [
    "El propietario entrega el apartamento limpio, pintado y con todas sus llaves.",
    "El inquilino avisará con tiempo antes de hacer cualquier cambio en las paredes.",
    "Las áreas comunes del edificio son de todos y cada quien las deja como las encontró.",
    "Cualquier daño que no sea por el uso normal lo repara quien lo causó, a su costo.",
]


def build(root: Path) -> None:
    for i in range(7):
        scene(i).save(put(root, f"OneDrive/Fotos/Boquete/IMG_{2040 + i}.jpg", "x"), quality=92)
    for i in range(3):
        scene(i).resize((800, 600)).save(put(root, f"Mi unidad/WhatsApp Images/IMG-2023{i}-WA.jpg", "x"), quality=60)
    for i in range(3, 6):
        put(root, f"Mi unidad/Camara/IMG_{2040 + i} (1).jpg", (root / f"OneDrive/Fotos/Boquete/IMG_{2040 + i}.jpg").read_bytes())
    for base in ("OneDrive/Universidad/HCI", "Mi unidad/Respaldo 2024/HCI"):
        pdf(root / base / "Propuesta.pdf", ["Una aplicación para avisar de calles en mal estado, con mapa, fotos y seguimiento de cada reporte hasta que alguien lo repare."])
        put(root, f"{base}/Prototipo.psd", b"8BPS" + blob(3, 2_500_000))
        put(root, f"{base}/Encuesta.bin", blob(1, 1_100_000))
    docx(root / "OneDrive/Universidad/Informe final.docx", TEXT[:5], "2026-05-01T10:00:00Z")
    docx(root / "OneDrive/Universidad/Informe.docx", TEXT[:3], "2026-01-01T10:00:00Z")
    docx(root / "Mi unidad/Entregas/transporte.docx", TEXT, "2026-02-01T10:00:00Z")
    put(root, "OneDrive/Universidad/Notas.docx", (root / "OneDrive/Universidad/Informe.docx").read_bytes()[:300])
    put(root, "OneDrive/Juegos/Moonfletch/Assets/arco.png", blob(8))
    put(root, "OneDrive/Juegos/Moonfletch/ProjectSettings/ProjectVersion.txt", "6000")
    for i in range(6):
        put(root, f"OneDrive/Juegos/Moonfletch/Library/{i}.bin", blob(20 + i, 1_500_000))
    put(root, "Mi unidad/Descargas/installer.exe", blob(4, 5_000_000))
    put(root, "Mi unidad/~$notas.docx", "x")
    put(root, "OneDrive/libro/capitulo.txt", "uno")
    with zipfile.ZipFile(put(root, "OneDrive/libro.zip", "x"), "w") as z:
        z.writestr("capitulo.txt", "uno")
    (root / "OneDrive/Nueva carpeta").mkdir()
    docx(root / "OneDrive/Casa/Contrato de alquiler.docx", [*LEASE, "El canon será de B/. 950.00 al mes, pagado el 5 de junio de 2026."], "2026-06-01T10:00:00Z")
    docx(root / "Mi unidad/Casa/Contrato de alquiler (viejo).docx", [*LEASE, "El canon será de B/. 850.00 al mes, pagado el 1 de mayo de 2026.", "Se permiten mascotas pequeñas."], "2026-05-01T10:00:00Z")
    paper(root / "Mi unidad/Escaneos/Escaneo 0012.pdf", TEXT[:5])
    put(root, "OneDrive/Universidad/Contrato.pdf", (FILES / "clave.pdf").read_bytes())
    put(root, "Mi unidad/Contratos/Contrato firmado.docx", (FILES / "clave.docx").read_bytes())
    movie(root / "OneDrive/Videos/Paseo a Boquete.mp4", (960, 720), 60)
    movie(root / "Mi unidad/WhatsApp Video/VID-2026-WA01.mp4", (320, 240), 60)
    put(root, 'Mi unidad/<img src=x onerror="window.hacked=1">.bin', blob(9))
    put(root, "OneDrive/copia rara.bin", blob(9))


def main() -> None:
    work = Path(tempfile.mkdtemp(prefix="criba-"))
    root = work / "casa"
    build(root)
    env = {**os.environ, "HOME": str(root), "CRIBA_HOME": str(work / "data"), "XDG_DATA_HOME": str(work / "share")}
    server = subprocess.Popen([sys.executable, "-m", "criba", "--no-browser", "--port", "0"], env=env, stdout=subprocess.PIPE, text=True)
    url = server.stdout.readline().split(" ", 1)[1].strip()
    errors: list[str] = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.environ.get("CHROME", "/usr/bin/google-chrome"), args=["--no-sandbox"])
            page = browser.new_context(viewport={"width": 1440, "height": 900}, locale="es-PA").new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

            def shot(name: str) -> None:
                if SHOTS:
                    page.wait_for_timeout(900)
                    page.screenshot(path=f"{SHOTS}/{name}.png")

            clean = url.split("?")[0]
            assert page.request.get(clean).status == 403
            page.goto(url)
            assert "key" not in page.url
            assert page.request.post(f"{clean}api/state", headers={"host": "evil.test"}, data="{}").status == 403
            page.get_by_role("button", name="OneDrive", exact=True).first.click()
            page.get_by_role("button", name="Google Drive", exact=True).first.click()
            expect(page.locator(".places li")).to_have_count(2)
            shot("home")
            box = page.get_by_role("button", name="Revisar", exact=True).bounding_box()
            assert box and box["y"] + box["height"] < 900, "the main button has to be in sight"
            page.get_by_placeholder("Pega la ruta").fill(str(root / "OneDrive/Fotos"))
            page.get_by_role("button", name="Agregar", exact=True).click()
            expect(page.locator("#live")).to_contain_text("Ya está dentro")
            page.get_by_role("button", name="Revisar", exact=True).click()
            page.wait_for_selector(".found", timeout=60_000)
            shot("found")
            nav = page.locator(".found nav button").all_inner_texts()
            print([n.replace("\n", " ") for n in nav])
            names = [n.split("\n")[0] for n in nav]
            assert names[:6] == ["Carpetas repetidas", "Copias", "Versiones", "Fotos parecidas", "No abren", "Se vuelve a crear solo"]
            assert names[6:] == ["Ya descomprimidos", "Instaladores viejos", "Temporales", "Carpetas vacías"]
            if SCANS:
                expect(page.locator("#deeper")).to_contain_text("1 escaneo")
            expect(page.locator("#deeper")).to_contain_text("2 videos")
            page.get_by_role("button", name="Ver qué ocupa el espacio").click()
            expect(page.locator(".space .in")).to_have_count(2)
            page.locator(".space .in").first.click()
            expect(page.locator(".trail b")).to_have_text("OneDrive")
            shot("space")
            boxes = [b.bounding_box() for b in page.locator(".space > *").all()]
            assert len(boxes) > 3 and all(b["width"] > 1 and b["height"] > 1 for b in boxes)
            whole = page.locator(".space").bounding_box()
            assert abs(sum(b["width"] * b["height"] for b in boxes) / (whole["width"] * whole["height"]) - 1) < 0.02
            assert all(b["x"] + b["width"] <= whole["x"] + whole["width"] + 3 and b["y"] + b["height"] <= whole["y"] + whole["height"] + 3 for b in boxes)
            page.locator(".trail button").first.click()
            expect(page.locator(".space .in")).to_have_count(2)
            page.get_by_role("button", name="Cerrar", exact=True).click()
            page.get_by_role("button", name="Marcar todas las copias").click()
            page.get_by_role("button", name="Mirar a fondo").click()
            shot("deeper")
            expect(page.locator("#live")).to_contain_text("Listo", timeout=60_000)
            # The marks stay where they were.
            expect(page.locator(".group .row.out")).to_have_count(1)
            page.get_by_role("button", name="Quitar marcas").click()
            page.get_by_placeholder("Contraseña").fill("no es")
            page.get_by_role("button", name="Abrir", exact=True).click()
            expect(page.locator("#live")).to_contain_text("no abre ninguno", timeout=30_000)
            page.get_by_placeholder("Contraseña").fill("clave1")
            page.get_by_role("button", name="Abrir", exact=True).click()
            expect(page.locator("#live")).to_contain_text("Abrí 2 archivos", timeout=30_000)
            expect(page.locator("#deeper section")).to_have_count(0)
            page.locator("[data-kind=films]").click()
            expect(page.locator(".note").last).to_contain_text("de la resolución")
            shot("films")
            page.locator("[data-kind=versions]").click()
            if SCANS:
                expect(page.locator(".groups")).to_contain_text("Escaneo 0012.pdf")
            expect(page.locator(".groups")).to_contain_text("Contrato firmado.docx")
            page.locator("[data-kind=folders]").click()
            page.get_by_role("button", name="Marcar todas las copias").click()
            expect(page.locator(".group .row.out")).to_have_count(1)
            assert "Respaldo 2024" in page.locator(".row.out .at").inner_text()
            shot("folders")
            # The last copy cannot be marked.
            page.locator(".group .row:not(.out) input").first.click()
            expect(page.locator("#live")).to_contain_text("Una copia tiene que quedarse")
            page.locator("[data-kind=twins]").click()
            page.get_by_role("button", name="Marcar todas las copias").click()
            shot("copies")
            page.locator("[data-kind=versions]").click()
            page.get_by_role("button", name="Marcar lo que no pierde nada").click()
            expect(page.locator(".group .row.out")).to_have_count(1)
            assert page.locator(".row.out .at").inner_text().endswith("Universidad/Informe.docx")
            expect(page.locator(".note.look", has_text="de su texto no está").first).to_be_visible()
            shot("versions")
            page.locator(".row", has_text="transporte.docx").get_by_role("button", name="Ver qué cambia").click()
            expect(page.locator("dialog")).to_contain_text("los planos, el presupuesto detallado")
            shot("compare")
            page.keyboard.press("Escape")
            page.locator(".row", has_text="(viejo)").get_by_role("button", name="Ver qué cambia").click()
            expect(page.locator(".changed .fact")).to_have_text(["dinero", "fecha"])
            shot("changes")
            page.keyboard.press("Escape")
            page.locator("[data-kind=damaged]").click()
            shot("damaged")
            page.locator("[data-kind=photos]").click()
            page.get_by_role("button", name="Marcar lo que no pierde nada").click()
            page.get_by_role("button", name="Ver en grande").first.click()
            for _ in range(100):
                if page.evaluate("document.querySelector('dialog img').naturalWidth"):
                    break
                page.wait_for_timeout(50)
            shot("large")
            page.keyboard.press("ArrowRight")
            page.keyboard.press("Escape")
            for _ in range(50):
                if page.evaluate("[...document.querySelectorAll('.picture img')].every(i => i.naturalWidth)"):
                    break
                page.wait_for_timeout(100)
            else:
                raise AssertionError("the photos do not show")
            shot("photos")
            for kind in ("made", "temp", "empty", "installer", "unpacked"):
                page.locator(f"[data-kind={kind}]").click()
                page.get_by_role("button", name="Marcar todo").click()
            page.get_by_role("button", name="Mandar a la papelera").click()
            page.wait_for_selector("dialog[open]")
            shot("confirm")
            before = {str(f.relative_to(root)) for f in root.rglob("*") if f.is_file()}
            page.get_by_role("button", name="Sí, a la papelera").click()
            page.wait_for_selector("dialog[open] h2:has-text('Moviste')", timeout=60_000)
            shot("done")
            after = {str(f.relative_to(root)) for f in root.rglob("*") if f.is_file()}
            gone = before - after
            print(len(gone), "files moved")
            assert not any(g.startswith("OneDrive/Fotos") or "Assets" in g for g in gone)
            assert "OneDrive/Universidad/HCI/Propuesta.pdf" in after and "Mi unidad/Respaldo 2024/HCI/Propuesta.pdf" in gone
            assert not (root / "OneDrive/Nueva carpeta").exists() and not (root / "OneDrive/Juegos/Moonfletch/Library").exists()
            trashed = list((work / "share/Trash/files").rglob("*"))
            assert len([f for f in trashed if f.is_file()]) == len(gone)
            log = [json.loads(x) for x in (work / "data/removed.jsonl").read_text("utf8").splitlines()]
            assert len(log) == len(gone)
            page.get_by_role("button", name="Deshacer").click()
            page.wait_for_selector("dialog[open] h2:has-text('en su lugar'), dialog[open] h2:has-text('Volvieron')", timeout=60_000)
            shot("undone")
            assert before - {str(f.relative_to(root)) for f in root.rglob("*") if f.is_file()} == set()
            page.keyboard.press("Escape")
            page.wait_for_selector(".found", timeout=60_000)
            for kind in ("folders", "twins", "versions", "photos", "made", "temp", "installer", "unpacked"):
                page.locator(f"[data-kind={kind}]").click()
                page.get_by_role("button", name="Marcar todas las copias").or_(page.get_by_role("button", name="Marcar lo que no pierde nada")).or_(page.get_by_role("button", name="Marcar todo")).click()
            page.get_by_role("button", name="Mandar a la papelera").click()
            page.get_by_role("button", name="Sí, a la papelera").click()
            page.wait_for_selector("dialog[open] h2:has-text('Moviste')", timeout=60_000)
            page.get_by_role("button", name="Seguir", exact=True).click()
            page.get_by_role("button", name="Revisar otra vez").click()
            page.wait_for_selector(".found", timeout=60_000)
            expect(page.locator("h1")).to_contain_text("Casi todo está en orden")
            expect(page.locator(".found nav button")).to_have_count(2)
            last = [n.split("\n")[0] for n in page.locator(".found nav button").all_inner_texts()]
            assert last == ["Versiones", "No abren"], last
            page.set_viewport_size({"width": 390, "height": 800})
            page.get_by_role("button", name="Cambiar lugares").click()
            shot("phone")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.locator("#lang").click()
            expect(page.locator("h1")).to_contain_text("Almost everything")
            assert page.evaluate("window.hacked") is None
            browser.close()
    finally:
        server.terminate()
    real = [e for e in errors if "403" not in e and "400" not in e]
    assert not real, real
    print("all good")


if __name__ == "__main__":
    start = time.time()
    main()
    print(f"{time.time() - start:.0f} s")
