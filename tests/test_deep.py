import json
import shutil
import time
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont
from test_criba import blob, put, scene
from test_reader import TEXT, docx

from criba import changes, film
from criba.app import App
from criba.find import Group
from criba.reader import answer
from criba.scan import Memory, Scan
from criba.sources import Entry, Source
from criba.workers import Readers, hands, spins

FILES = Path(__file__).parent / "files"


def scan_of(*folders: Path, **options) -> Scan:
    scan = Scan([Source(f.name, f.name, "folder", "none", str(f)) for f in folders], **options)
    scan.run()
    return scan


def names(scan: Scan, kind: str) -> list[set[str]]:
    return [{scan.entries[i].name for i in g.entries} for g in scan.groups if g.kind == kind]


def paper(file: Path, lines: list[str], dpi: int = 150) -> Path:
    for name in ("DejaVuSans.ttf", "LiberationSans-Regular.ttf", "arial.ttf"):
        try:
            font = ImageFont.truetype(name, 26)
            break
        except OSError:
            continue
    else:
        pytest.skip("no font")
    image = Image.new("RGB", (1240, 1754), "white")
    y = 100
    for line in lines:
        words, row = line.split(), ""
        for w in [*words, None]:
            if w is None or font.getlength(f"{row} {w}") > 1000:
                ImageDraw.Draw(image).text((100, y), row, font=font, fill="black")
                y, row = y + 42, w or ""
            else:
                row = f"{row} {w}".strip()
    file.parent.mkdir(parents=True, exist_ok=True)
    image.save(file, resolution=dpi)
    return file


def movie(file: Path, size: tuple[int, int], seed: int, seconds: int = 6, still: bool = False) -> Path:
    import av

    file.parent.mkdir(parents=True, exist_ok=True)
    with av.open(str(file), "w") as out:
        stream = out.add_stream("mpeg4", rate=10)
        stream.width, stream.height, stream.pix_fmt = *size, "yuv420p"
        for k in range(seconds * 10):
            picture = scene(seed if still else seed + k // 10).resize(size)
            for packet in stream.encode(av.VideoFrame.from_image(picture)):
                out.mux(packet)
        for packet in stream.encode():
            out.mux(packet)
    return file


# Old Office files


def test_reads_office_files_from_before_2007():
    word = answer({"path": str(FILES / "informe.doc"), "do": "text"})["text"]
    assert word[1] == "1 El pingüino — ¿cuántos años? “comillas” 100 €"
    assert "celda uno" in word and "Ver enlace visible" in word
    assert answer({"path": str(FILES / "datos.xls"), "do": "text"})["text"][1] == "Muñoz | 33 | 1250.75"
    assert answer({"path": str(FILES / "charla.ppt"), "do": "text"})["text"] == ["Presentación del señor Muñoz"]


def test_a_broken_old_file_does_not_stop_anything(tmp_path):
    for cut in (600, 3000, 9000):
        put(tmp_path, f"{cut}.doc", (FILES / "informe.doc").read_bytes()[:cut])
        assert answer({"path": str(tmp_path / f"{cut}.doc"), "do": "study"})["state"] in ("unread", "damaged")


def test_an_old_word_file_is_compared_with_a_new_one(tmp_path):
    shutil.copy(FILES / "informe.doc", tmp_path / "viejo.doc")
    docx(tmp_path / "nuevo.docx", answer({"path": str(FILES / "informe.doc"), "do": "text"})["text"], "2026-05-01T10:00:00Z")
    assert names(scan_of(tmp_path), "versions") == [{"viejo.doc", "nuevo.docx"}]


# Passwords


@pytest.mark.parametrize("name", ["clave.pdf", "clave.docx"])
def test_a_password_opens_only_its_files(name):
    pytest.importorskip("msoffcrypto")
    ask = {"path": str(FILES / name)}
    assert answer({**ask, "do": "study"})["state"] == "locked"
    assert answer({**ask, "do": "unlock", "keys": ["otra"]})["state"] == "locked"
    assert answer({**ask, "do": "unlock", "keys": ["otra", "clave1"]})["words"] > 300


def test_what_a_password_opened_is_compared_and_never_saved(tmp_path):
    pytest.importorskip("msoffcrypto")
    place = tmp_path / "casa"
    for name in ("clave.pdf", "clave.docx"):
        shutil.copy(FILES / name, put(place, name, "x"))
    scan = scan_of(place)
    assert not names(scan, "versions")
    assert len(scan.later()["locked"]) == 2
    scan.deeper(["clave1"])
    assert scan.extra["opened"] == 2 and names(scan, "versions") == [{"clave.pdf", "clave.docx"}]
    saved = b"".join(f.read_bytes() for f in (tmp_path / "home").rglob("*") if f.is_file())
    assert b"clave1" not in saved
    assert len(scan_of(place).later()["locked"]) == 2


# Scans


def test_a_scan_is_compared_with_the_document_it_came_from(tmp_path):
    pytest.importorskip("legible")
    docx(tmp_path / "informe.docx", TEXT, "2026-05-01T10:00:00Z")
    paper(tmp_path / "escaneo.pdf", TEXT)
    scan = scan_of(tmp_path)
    assert not names(scan, "versions") and len(scan.later()["scans"]) == 1
    scan.deeper([])
    assert names(scan, "versions") == [{"informe.docx", "escaneo.pdf"}]
    group = next(g for g in scan.groups if g.kind == "versions")
    # The document stays, although the scan is newer.
    assert scan.entries[group.keep].name == "informe.docx" and group.notes[group.entries[1]][0] == "paper" and group.careful == group.entries[1:]
    assert "scans" not in scan.later()
    saved = Memory()
    kept = [saved.page(k, scan.entries[group.entries[1]]) for (k,) in saved.db.execute("select path from pages where path like '%|scans'")]
    saved.close()
    assert kept and all("text" not in x for x in kept)
    # The second time it is remembered.
    again = scan_of(tmp_path)
    start = time.time()
    again.deeper([])
    assert names(again, "versions") == [{"informe.docx", "escaneo.pdf"}] and time.time() - start < 1


# Videos


def test_the_same_video_in_another_size(tmp_path):
    pytest.importorskip("av")
    movie(tmp_path / "paseo.mp4", (640, 480), 1)
    movie(tmp_path / "paseo wa.mp4", (320, 240), 1)
    movie(tmp_path / "otro.mp4", (640, 480), 40)
    movie(tmp_path / "largo.mp4", (640, 480), 1, seconds=9)
    movie(tmp_path / "quieto a.mp4", (640, 480), 7, still=True)
    movie(tmp_path / "quieto b.mp4", (320, 240), 7, still=True)
    scan = scan_of(tmp_path)
    scan.deeper([])
    assert names(scan, "films") == [{"paseo.mp4", "paseo wa.mp4"}]
    group = next(g for g in scan.groups if g.kind == "films")
    assert scan.entries[group.keep].name == "paseo.mp4" and group.careful == group.entries[1:]
    assert group.notes[group.entries[1]] == ["smaller_film", 25]


def test_a_video_that_is_only_sound_or_broken(tmp_path):
    pytest.importorskip("av")
    put(tmp_path, "roto.mkv", b"\x1aE\xdf\xa3" + blob(2, 5000))
    assert "film" not in answer({"path": str(tmp_path / "roto.mkv"), "do": "film"})
    assert film.moves({"shown": []}) is False


# Eyes


def test_eyes_change_the_photo_that_stays():
    scan = Scan([])
    scan.entries = {i: Entry("a", f"{i}.jpg", 100, 0) for i in range(3)}
    open_, shut = [[0.4, 0.3, 0.33], [0.7, 0.3, 0.31]], [[0.41, 0.3, 0.22], [0.7, 0.31, 0.32]]
    scan.seen = {0: {"eyes": shut}, 1: {"eyes": open_}, 2: {"eyes": shut}}
    g = Group("photos", [0, 1, 2], keep=0, notes={1: ["burst"], 2: ["burst"]}, careful=[1, 2], why="quality")
    scan._eyes(g)
    assert g.keep == 1 and g.entries[0] == 1 and g.why == "eyes"
    assert g.notes == {0: ["eyes", 1], 2: ["eyes", 1]} and set(g.careful) == {0, 2}


def test_someone_with_narrow_eyes_is_not_called_asleep():
    from criba.eyes import closed

    assert closed([[0.5, 0.5, 0.25]], [[[0.5, 0.5, 0.26]], [[0.5, 0.5, 0.27]]]) == 0
    assert closed([[0.5, 0.5, 0.2]], []) == 0


def test_a_photo_without_faces(tmp_path):
    pytest.importorskip("onnxruntime")
    scene(3).save(tmp_path / "a.jpg")
    assert answer({"path": str(tmp_path / "a.jpg"), "do": "eyes"}) == {"eyes": []}


# Speed, and what happens when it is cut


def test_only_the_fingerprints_that_are_needed(tmp_path):
    for n in "ab":
        put(tmp_path, n, blob(1, 5000))
    assert {tuple(e.hashes) for e in scan_of(tmp_path).entries.values()} == {("sha256",)}


def test_a_batch_with_a_file_that_breaks_the_reader(tmp_path):
    for i in range(5):
        put(tmp_path, f"{i}.txt", f"archivo {i} con cinco o seis palabras distintas")
    readers = Readers(1)
    real = readers.ask
    readers.ask = lambda **q: {"state": "unread", "why": "crash"} if "many" in q else real(**q)  # type: ignore[method-assign]
    try:
        found = readers.many([{"path": str(tmp_path / f"{i}.txt"), "do": "study", "see": False} for i in range(5)])
    finally:
        readers.close()
    assert [f["state"] for f in found] == ["ok"] * 5


def test_hands_follow_the_computer(monkeypatch, tmp_path):
    assert isinstance(spins(str(tmp_path)), bool) and spins(str(tmp_path / "missing")) is False
    monkeypatch.setattr("criba.workers.spins", lambda f: f == "slow")
    monkeypatch.setattr("os.cpu_count", lambda: 24)
    assert hands(["fast"]) == 12 and hands(["fast", "slow"]) == 2
    monkeypatch.setattr("os.cpu_count", lambda: 1)
    assert hands([]) == 2


def test_enough_shows_what_is_known(tmp_path):
    for n in "ab":
        put(tmp_path, f"{n}.bin", blob(1, 5000))
    for i in range(200):
        put(tmp_path, f"{i}.txt", f"texto número {i} " * 9)
    scan = Scan([Source("x", "x", "folder", "none", str(tmp_path))])
    scan.enough.set()
    scan.run()
    assert scan.step == "ready" and names(scan, "twins") == [{"a.bin", "b.bin"}] and scan.info["left"] > 0


def test_a_review_that_was_cut_can_continue(tmp_path):
    put(tmp_path / "casa", "a.txt", "hola")
    app = App()
    app.add_folder({"path": str(tmp_path / "casa")})
    app.halfway.write_text(json.dumps({"open_cloud": False, "photos": False}))
    app = App()
    assert app.state({})["unfinished"]
    app.start({"resume": True})
    for _ in range(200):
        if app.scan.step == "ready":
            break
        time.sleep(0.05)
    time.sleep(0.1)
    assert app.scan.see_photos is False and not app.halfway.exists() and not app.state({})["unfinished"]


def test_groups_keep_their_number_after_a_closer_look(tmp_path):
    docx(tmp_path / "a.docx", TEXT, "2026-05-01T10:00:00Z")
    docx(tmp_path / "b.docx", TEXT[:-1], "2026-04-01T10:00:00Z")
    scan = scan_of(tmp_path)
    before = [(g.id, g.kind, g.entries) for g in scan.groups]
    scan.deeper([])
    assert [(g.id, g.kind, g.entries) for g in scan.groups] == before


def test_nothing_is_removed_while_it_looks_closer(tmp_path):
    for n in "ab":
        put(tmp_path / "casa", f"{n}.bin", blob(1, 5000))
    app = App()
    app.add_folder({"path": str(tmp_path / "casa")})
    app.start({})
    while app.scan.step != "ready":
        time.sleep(0.02)
    app.scan.extra = {"step": "scans", "done": 0, "total": 1}
    with pytest.raises(Exception, match="busy"):
        app.take({"entries": [app.scan.groups[0].entries[1]]})
    assert app.busy()




# What changed


def test_changes_point_out_the_facts():
    a = ["El canon será de B/. 850.00 al mes.", "El plazo es de 12 meses.", "Firma el arrendador.", "Se permiten mascotas."]
    b = ["El canon será de B/. 950.00 al mes.", "El plazo es de 24 meses.", "Firma el arrendador.", "El agua la paga el dueño del edificio."]
    found = changes.between(a, b, together=False)
    assert [c["facts"] for c in found["changed"]] == [["money"], ["term"]]
    assert found["changed"][0]["parts"] == [[0, "El canon será de B/."], [1, "850.00"], [2, "950.00"], [0, "al mes."]]
    assert found["only"] == [["Se permiten mascotas."], ["El agua la paga el dueño del edificio."]]


def test_lines_cut_in_another_place_are_not_changes():
    assert changes.between(["Uno dos tres. Cuatro", "cinco seis."], ["Uno dos", "tres.", "Cuatro cinco seis."], together=True) == {"changed": [], "only": [[], []]}


@pytest.mark.parametrize(("text", "kind"), [("$1,200.50", "money"), ("300 balboas", "money"), ("12,5 %", "percent"), ("3 de mayo de 2026", "date"), ("March 4, 2027", "date"), ("2026-05-01", "date"), ("30 días", "term")])
def test_facts(text, kind):
    assert [k for k, v in changes._facts(f"antes {text} después").items() if v] == [kind]
