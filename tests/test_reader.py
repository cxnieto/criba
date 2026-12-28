"""What is inside the files: documents, sound, photos, damaged ones, and coming back from the trash."""

import json
import os
import struct
import sys
import textwrap
import threading
import time
import zipfile
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageEnhance
from test_criba import OLD, blob, ids, of, place, put, run, scene, take

from criba import app, bin, photos, reader
from criba.rclone import explain
from criba.sources import Source, walk
from criba.workers import Readers

TEXT = [
    "La ciudad creció alrededor del canal y sus barrios guardan esa historia en los nombres de las calles.", "Cada mañana miles de personas cruzan el puente para llegar al trabajo y vuelven al caer la tarde.",
    "Este informe propone tres rutas nuevas de transporte y compara su costo durante los próximos cinco años.", "La primera ruta sigue la costa, la segunda atraviesa el centro y la tercera une las dos universidades.",
    "Los vecinos fueron consultados en octubre y prefirieron la segunda opción por una diferencia pequeña.", "Al final se incluyen los planos, el presupuesto detallado y la lista de personas que participaron.",
]


def docx(path: Path, text: list[str], modified: str = "2026-01-01T10:00:00Z", image: bytes = b"", author: str = "a") -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", "<w:document><w:body>" + "".join(f'<w:p><w:r><w:t xml:space="preserve">{t[:20]}</w:t></w:r><w:r><w:t>{t[20:]}</w:t></w:r></w:p>' for t in text) + "</w:body></w:document>")
        z.writestr("docProps/core.xml", f"<x><dc:creator>{author}</dc:creator><dcterms:modified>{modified}</dcterms:modified></x>")
        if image:
            z.writestr("word/media/image1.png", image)
    os.utime(path, (OLD, OLD))
    return path.read_bytes()


def pdf(path: Path, text: list[str]) -> None:
    """A small PDF written by hand, with real text in it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [r for t in text for r in textwrap.wrap(t, 70)]
    body = b"BT /F1 9 Tf 40 760 Td 12 TL " + b" ".join(b"(" + r.encode("cp1252").replace(b"(", b"\\(").replace(b")", b"\\)") + b") Tj T*" for r in rows) + b" ET"
    parts = [
        b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>", b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
        b"<</Length %d>>stream\n" % len(body) + body + b"\nendstream", b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica/Encoding/WinAnsiEncoding>>",
    ]
    out, spots = b"%PDF-1.4\n", []
    for i, p in enumerate(parts, 1):
        spots.append(len(out))
        out += b"%d 0 obj" % i + p + b"endobj\n"
    table = len(out)
    out += b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % s for s in spots) + b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % table
    path.write_bytes(out)
    os.utime(path, (OLD, OLD))


def notes(scan, kind: str) -> dict[str, tuple[str, bool]]:
    return {scan.entries[i].path: (n[0], i in g.careful) for g in scan.groups if g.kind == kind for i, n in g.notes.items()}


def test_documents_are_compared_by_what_they_say(tmp_path):
    root = tmp_path / "x"
    docx(root / "Informe final.docx", TEXT, "2026-05-01T10:00:00Z")
    docx(root / "viejos/borrador.docx", TEXT[:4], "2026-01-01T10:00:00Z")
    docx(root / "viejos/otro nombre.docx", TEXT, "2026-02-01T10:00:00Z", author="b")
    docx(root / "viejos/con notas.docx", [*TEXT, "Recordar que la profesora pidió cambiar la portada y agregar las encuestas completas antes del viernes."], "2026-03-01T10:00:00Z")
    pdf(root / "entrega.pdf", TEXT)
    docx(root / "Receta.docx", ["Mezcla la harina con la mantequilla fría hasta que parezca arena y deja reposar la masa una hora en la nevera antes de estirarla con el rodillo."])
    scan = run(place(root))
    [g] = [g for g in scan.groups if g.kind == "versions"]
    assert {scan.entries[i].path for i in g.entries} == {"Informe final.docx", "viejos/borrador.docx", "viejos/otro nombre.docx", "viejos/con notas.docx", "entrega.pdf"}
    assert scan.entries[g.keep].path == "Informe final.docx"
    assert notes(scan, "versions") == {
        "viejos/borrador.docx": ("inside", False), "viejos/otro nombre.docx": ("same_text", False), "viejos/con notas.docx": ("more", True), "entrega.pdf": ("format", True), "Informe final.docx": ("shorter", False),
    }


def test_two_versions_are_enough_and_unrelated_ones_are_not(tmp_path):
    root = tmp_path / "x"
    docx(root / "Tarea.docx", TEXT[:3], "2026-01-01T10:00:00Z")
    docx(root / "Tarea v2.docx", TEXT[:4], "2026-02-01T10:00:00Z")
    docx(root / "Ensayo.docx", [TEXT[4], TEXT[5]] * 2, "2026-01-01T10:00:00Z")
    docx(root / "Ensayo final.docx", ["Una planta de cacao tarda cuatro años en dar su primera cosecha y necesita la sombra de árboles más altos para crecer sana en la finca."] * 2, "2026-02-01T10:00:00Z")
    assert of(run(place(root)), "versions") == [["Tarea v2.docx", "Tarea.docx"]]


def test_the_same_text_with_other_pictures_needs_a_look(tmp_path):
    root = tmp_path / "x"
    docx(root / "a.docx", TEXT, "2026-02-01T10:00:00Z", image=blob(1))
    docx(root / "b.docx", TEXT, "2026-01-01T10:00:00Z", image=blob(2))
    assert notes(run(place(root)), "versions") == {"b.docx": ("pictures", True)}


def test_forms_with_other_data_are_never_marked_alone(tmp_path):
    root = tmp_path / "x"
    for month, amount in (("enero", "1,204.50"), ("febrero", "980.00"), ("marzo", "1,377.25")):
        docx(root / f"factura {month}.docx", [*TEXT, f"Factura del mes de {month} por un total de {amount} balboas a nombre de la empresa."], f"2026-0{('enero', 'febrero', 'marzo').index(month) + 1}-02T10:00:00Z")
    assert all(look for _, look in notes(run(place(root)), "versions").values())


def test_a_sheet_and_a_talk_have_text(tmp_path):
    with zipfile.ZipFile(tmp_path / "a.xlsx", "w") as z:
        z.writestr("xl/sharedStrings.xml", "<sst><si><t>Gasto</t></si><si><r><t>Bus</t></r><r><t> largo</t></r></si></sst>")
        z.writestr("xl/worksheets/sheet1.xml", '<sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1"/><c r="C1" t="s"><v>1</v></c></row><row r="2"><c r="A2"><f>SUM(B1:B9)</f><v>45</v></c></row></sheetData>')
    assert reader.paragraphs(tmp_path / "a.xlsx", ".xlsx") == ["Gasto | Bus largo", "=SUM(B1:B9) | 45"]
    with zipfile.ZipFile(tmp_path / "a.pptx", "w") as z:
        for n in (10, 2):
            z.writestr(f"ppt/slides/slide{n}.xml", f"<a:p><a:r><a:t>Página {n} &amp; más</a:t></a:r></a:p>")
    assert reader.paragraphs(tmp_path / "a.pptx", ".pptx") == ["Página 2 & más", "Página 10 & más"]


def test_damaged_files_are_found(tmp_path):
    root = tmp_path / "x"
    whole = docx(root / "sano/tesis.docx", TEXT)
    put(root, "roto/tesis.docx", whole[: len(whole) // 2])
    put(root, "vacio.pdf", bytes(30_000))
    put(root, "texto.pdf", "esto no es un pdf")
    scene(1).save(put(root, "foto.jpg", "x"), quality=92)
    data = (root / "foto.jpg").read_bytes()
    put(root, "cortada.jpg", data[: len(data) // 3])
    put(root, "clip.mp4", struct.pack(">I", 24) + b"ftypmp42" + bytes(12) + struct.pack(">I", 90_000) + b"mdat" + blob(1))
    put(root, "raro.xyz", blob(3))
    found = notes(run(place(root)), "damaged")
    assert found == {"roto/tesis.docx": ("healthy", False), "vacio.pdf": ("blank", True), "texto.pdf": ("damaged", True), "cortada.jpg": ("damaged", True), "clip.mp4": ("damaged", True)}


def test_a_file_with_a_password_is_not_damaged(tmp_path):
    root = tmp_path / "x"
    put(root, "secreto.docx", reader.OLE + blob(1))
    scan = run(place(root))
    assert not of(scan, "damaged") and scan.info["opened"]["locked"] == 1


def test_the_same_song_with_other_labels(tmp_path):
    root = tmp_path / "x"
    sound = b"\xff\xfb\x90\x64" + blob(7, 40_000)

    def tag(text: bytes) -> bytes:
        n = len(text)
        return b"ID3\3\0\0" + bytes([n >> 21 & 127, n >> 14 & 127, n >> 7 & 127, n & 127]) + text

    put(root, "a.mp3", tag(b"T" * 900) + sound)
    put(root, "b.mp3", sound + b"TAG" + b"x" * 125)
    put(root, "c.mp3", tag(b"T" * 300) + sound[:-1] + b"?")
    scan = run(place(root))
    assert of(scan, "inside") == [["a.mp3", "b.mp3"]]
    done, _ = take(scan, "b.mp3")
    assert done == ["b.mp3"]


def test_what_stays_is_checked_before_removing(tmp_path):
    root = tmp_path / "x"
    docx(root / "a.docx", TEXT, "2026-02-01T10:00:00Z")
    docx(root / "b.docx", TEXT, "2026-01-01T10:00:00Z", author="b")
    scan = run(place(root))
    (root / "a.docx").unlink()
    assert take(scan, "b.docx") == ([], ["keeper_gone"])
    assert (root / "b.docx").exists()


def test_zips_with_the_same_things_inside(tmp_path):
    root = tmp_path / "x"
    for name, way in (("a.zip", zipfile.ZIP_STORED), ("b.zip", zipfile.ZIP_DEFLATED)):
        with zipfile.ZipFile(put(root, name, "x"), "w", way) as z:
            z.writestr("uno.bin", blob(1))
    assert len(of(run(place(root)), "inside")[0]) == 2


def test_photos_that_changed_are_not_marked(tmp_path):
    root = tmp_path / "x"
    base = scene(4)
    base.save(put(root, "IMG_1.jpg", "x"), quality=95)
    base.resize((900, 675)).save(put(root, "chica.jpg", "x"), quality=80)
    base.resize((1000, 750)).convert("L").convert("RGB").save(put(root, "gris.jpg", "x"), quality=85)
    marked = base.resize((1100, 825))
    ImageDraw.Draw(marked).rectangle((60, 60, 420, 300), fill="white")
    marked.save(put(root, "tapada.jpg", "x"), quality=85)
    ImageEnhance.Brightness(base.resize((950, 712))).enhance(1.01).save(put(root, "IMG_1-edited.jpg", "x"), quality=85)
    base.resize((980, 735)).save(put(root, "IMG_9.jpg", "x"), quality=85)
    put(root, "IMG_9.mov", b"\0\0\0\x18ftypqt  " + bytes(12) + b"\0\0\0\x08moov")
    found = notes(run(place(root)), "photos")
    assert found["chica.jpg"] == ("smaller", False)
    assert found["gris.jpg"] == ("edited", True) and found["IMG_1-edited.jpg"] == ("edited", True) and found["IMG_9.jpg"] == ("pair", True)
    assert found.get("tapada.jpg", ("edited", True)) == ("edited", True)


def test_shots_of_a_burst(tmp_path):
    a = photos.Look(0b1010, bytes(256), 100, 1, 1000, False, bytes(192))
    b = photos.Look(0b1010, bytes(256), 100, 1, 1002, False, bytes(192))
    assert photos.differs(a, b) == "burst" and photos.differs(a, a) == ""


def test_a_decoder_that_hangs_or_dies_does_not_stop_the_review(tmp_path):
    good = put(tmp_path, "a.txt", "hola " * 30)
    readers = Readers(1)
    try:
        assert readers.ask(do="study", path=str(good))["words"] == 30
        first = next(iter(readers.all))
        first.kill()
        first.wait()
        assert readers.ask(do="study", path=str(good))["words"] == 30
        if os.name != "nt":
            os.mkfifo(tmp_path / "never.txt")
            assert readers.ask(timeout=1, do="text", path=str(tmp_path / "never.txt"))["why"] == "slow"
        assert readers.ask(do="study", path=str(good))["words"] == 30
    finally:
        readers.close()


def test_it_remembers_what_it_read(tmp_path, monkeypatch):
    root = tmp_path / "x"
    docx(root / "a.docx", TEXT)
    run(place(root))
    monkeypatch.setattr(Readers, "ask", lambda *_a, **_k: pytest.fail("read again"))
    assert run(place(root)).info["opened"]["documents"] == 1


def test_a_place_only_to_look_at(tmp_path):
    put(tmp_path, "x/a.bin", blob(1))
    put(tmp_path, "y/a.bin", blob(1))
    mine, theirs = place(tmp_path / "x", "x"), place(tmp_path / "y", "y")
    theirs.look_only = True
    scan = run(mine, theirs)
    [g] = scan.groups
    from criba import remove

    done, kept = remove.take([i for i in g.entries if scan.entries[i].source == "y"], scan.groups, scan.entries, scan.sources, lambda *_: None, lambda: False)
    assert not done and kept[0][1] == "look_only"


@pytest.mark.skipif(sys.platform == "darwin", reason="put back by hand there")
def test_back_from_the_trash(tmp_path):
    root = tmp_path / "x"
    put(root, "a/uno.bin", blob(1))
    put(root, "b/uno.bin", blob(1))
    scan = run(place(root))
    [done], _ = take(scan, "b/uno.bin")
    file = root / done
    assert not file.exists()
    bin.restore(file, 5000)
    assert file.read_bytes() == blob(1)
    with pytest.raises(bin.NotThereError):
        bin.restore(file, 5000)


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs a folder that can be closed")
def test_a_closed_folder_is_said(tmp_path):
    put(tmp_path, "x/no/a.bin", blob(1))
    (tmp_path / "x/no").chmod(0)
    closed: list[str] = []
    list(walk(place(tmp_path / "x"), lambda _: None, [], closed))
    (tmp_path / "x/no").chmod(0o700)
    assert closed == ["no"]


def test_a_disk_that_went_away_is_an_error(tmp_path):
    with pytest.raises(OSError):
        list(walk(Source("a", "a", "folder", "none", str(tmp_path / "gone")), lambda _: None, []))


def test_errors_of_the_clouds():
    said = {
        'couldn\'t fetch token: oauth2: "invalid_grant"': "expired", "googleapi: Error 403: User rate limit exceeded., userRateLimitExceeded": "limit", "dial tcp: lookup graph.microsoft.com: no such host": "offline",
        "Error 403: The user's Drive storage quota has been exceeded., storageQuotaExceeded": "full", "ERROR : something else": "something else",
    }
    for text, cause in said.items():
        assert explain(text).endswith(cause), text


def test_the_page_keeps_its_memory_in_order(home):
    folder = put(home, "home/places.json", "{half").parent
    a = app.App()
    assert a.sources == [] and (folder / "places.broken").exists()
    put(home, "x/a.bin", blob(1))
    put(home, "x/b.bin", blob(1))
    a.add_folder({"path": str(home / "x")})

    def look():
        a.start({})
        while a.scan.step not in ("ready", "failed"):
            time.sleep(0.02)
        return a.result({})["groups"]

    [g] = look()
    a.hush({"id": g["id"]})
    assert look() == []
    a.unhush({})
    assert len(look()) == 1
    text = a.report({})["text"]
    assert "a.bin" not in text and str(home) not in text and "Opened" in text


def test_the_map_adds_up_and_goes_inside(home):
    put(home, "x/fotos/a.bin", blob(1))
    put(home, "x/fotos/viaje/b.bin", blob(1))
    put(home, "x/solo.bin", blob(2) * 3)
    a = app.App()
    a.add_folder({"path": str(home / "x")})
    a.start({})
    while a.scan.step not in ("ready", "failed"):
        time.sleep(0.02)
    one, sid = len(blob(1)), a.sources[0].id
    places = a.space({})
    assert places["items"] == [[sid, one * 2 + len(blob(2)) * 3, 3, True, one]] and places["extra"] == one
    top = a.space({"source": sid})
    assert [i[0] for i in top["items"]] == ["solo.bin", "fotos"] and top["size"] == places["size"]
    assert top["items"][1][2:] == [2, True, one]
    inside = a.space({"source": sid, "path": "fotos"})
    assert {i[0]: i[3] for i in inside["items"]} == {"a.bin": False, "viaje": True}
    assert a.space({"source": sid, "path": "foto"})["items"] == []
    with pytest.raises(app.Bad):
        a.space({"source": "nope"})


def test_it_closes_when_nobody_looks(home):
    a = app.App()
    server, _ = app.make(a, 0)
    threading.Thread(target=app._leave, args=(a, server, 3, 0.05), daemon=True).start()
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    for _ in range(6):
        a.ping({})
        time.sleep(0.05)
    assert t.is_alive()
    t.join(3)
    assert not t.is_alive()


def test_what_two_documents_change(home):
    docx(home / "x/a.docx", TEXT, "2026-02-01T10:00:00Z")
    docx(home / "x/b.docx", [*TEXT[1:], "Algo que solo está aquí."], "2026-01-01T10:00:00Z")
    a = app.App()
    a.add_folder({"path": str(home / "x")})
    a.start({})
    while a.scan.step not in ("ready", "failed"):
        time.sleep(0.02)
    [new], [old] = ids(a.scan, "a.docx"), ids(a.scan, "b.docx")
    assert a.compare({"ids": [old, new]})["only"] == [["Algo que solo está aquí."], [TEXT[0]]]
    json.dumps(a.result({}))
    assert Image  # the photos of the other tests need it
