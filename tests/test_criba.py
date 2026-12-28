import os
import subprocess
import time
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFilter

from criba import photos, rclone, remove
from criba.find import equal, twins
from criba.hashes import DropboxHash, QuickXor
from criba.projects import base_name
from criba.scan import Scan
from criba.sources import Entry, Source

OLD = time.time() - 400 * 86400


def put(root: Path, path: str, data: bytes | str = b"", when: float = OLD) -> Path:
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(data.encode() if isinstance(data, str) else data)
    os.utime(file, (when, when))
    return file


def blob(seed: int, size: int = 5000) -> bytes:
    return bytes((seed * 31 + i * i) % 251 for i in range(size))


def place(root: Path, name: str = "a", service: str = "none") -> Source:
    return Source(name, name, "folder", service, str(root))


def run(*sources: Source, **options) -> Scan:
    scan = Scan(list(sources), sources[0].id, **options)
    scan.run()
    assert scan.step == "ready"
    return scan


def of(scan: Scan, kind: str) -> list[list[str]]:
    return [[scan.entries[i].path for i in g.entries] for g in scan.groups if g.kind == kind]


def ids(scan: Scan, *paths: str) -> list[int]:
    return [i for p in paths for i, e in scan.entries.items() if e.path == p]


def take(scan: Scan, *paths: str):
    done, kept = remove.take(ids(scan, *paths), scan.groups, scan.entries, scan.sources, lambda *_: None, lambda: False)
    return [scan.entries[i].path for i in done], [why for _, why in kept]


def test_hashes_like_the_clouds():
    # Values from the documentation of Dropbox and from rclone's own tests.
    q = QuickXor()
    q.update(b"hola\n")
    assert q.hexdigest() == "6878031bc2a00000000000000500000000000000"
    a, b = QuickXor(), QuickXor()
    data = blob(3, 1000)
    a.update(data)
    for i in range(0, 1000, 7):
        b.update(data[i : i + 7])
    assert a.hexdigest() == b.hexdigest()
    d = DropboxHash()
    d.update(b"hola\n")
    assert d.hexdigest() == "32d1138b8357ad80edba1f0dd5bd6d50a131950f2edd485dd32d26dc5d1120f8"


def test_twins_keep_the_good_copy(tmp_path):
    root = tmp_path / "x"
    put(root, "Fotos/playa.bin", blob(1))
    put(root, "Descargas/playa (1).bin", blob(1), OLD - 9)
    put(root, "Fotos/otra.bin", blob(2))
    scan = run(place(root))
    assert of(scan, "twins") == [["Fotos/playa.bin", "Descargas/playa (1).bin"]]
    assert take(scan, "Descargas/playa (1).bin")[0] == ["Descargas/playa (1).bin"]
    assert (root / "Fotos/playa.bin").exists() and not (root / "Descargas/playa (1).bin").exists()
    if os.name != "nt":
        assert list((tmp_path / "trash").rglob("playa*"))


def test_never_all_the_copies(tmp_path):
    root = tmp_path / "x"
    put(root, "a.bin", blob(1))
    put(root, "b/c.bin", blob(1))
    scan = run(place(root))
    with pytest.raises(remove.RefusedError, match="all_copies"):
        take(scan, "a.bin", "b/c.bin")
    assert (root / "a.bin").exists() and (root / "b/c.bin").exists()


@pytest.mark.parametrize("what", ["kept copy gone", "kept copy changed", "kept copy changed in secret", "this one changed"])
def test_checks_again_before_removing(tmp_path, what):
    root = tmp_path / "x"
    keep, extra = put(root, "a.bin", blob(1)), put(root, "z/copia.bin", blob(1))
    scan = run(place(root))
    if what == "kept copy gone":
        keep.unlink()
    elif what == "kept copy changed":
        put(root, "a.bin", blob(9))
    elif what == "kept copy changed in secret":
        put(root, "a.bin", blob(9), OLD + 100)
    else:
        put(root, "z/copia.bin", blob(1) + b"more")
    done, why = take(scan, "z/copia.bin")
    assert done == [] and why[0] in ("not_equal", "changed") and extra.exists()


def test_same_file_twice_is_not_a_copy(tmp_path):
    root = tmp_path / "x"
    put(root, "a.bin", blob(1))
    os.link(root / "a.bin", root / "b.bin")
    (root / "c.bin").symlink_to(root / "a.bin")
    assert not run(place(root)).groups


def test_whole_folders(tmp_path):
    root = tmp_path / "x"
    for base in ("Viaje", "Respaldo/Viaje copia"):
        for i in range(4):
            put(root, f"{base}/dia/{i}.bin", blob(i))
        put(root, f"{base}/nota.txt", "corta")
    scan = run(place(root))
    (g,) = [g for g in scan.groups if g.kind == "folders"]
    assert g.folders == [("a", "Viaje"), ("a", "Respaldo/Viaje copia")]
    assert not of(scan, "twins")
    done, _ = remove.take(g.sets[1], scan.groups, scan.entries, scan.sources, lambda *_: None, lambda: False)
    assert len(done) == 5 and (root / "Viaje/dia/3.bin").exists() and not list((root / "Respaldo").rglob("*.bin"))
    with pytest.raises(remove.RefusedError):
        remove.check(scan.groups, set(g.entries))


def test_projects_are_left_alone(tmp_path):
    root = tmp_path / "x"
    for game in ("Uno", "Dos"):
        put(root, f"{game}/Assets/shared.png", blob(1))
        put(root, f"{game}/Assets/a.tmp", "x")
        put(root, f"{game}/ProjectSettings/ProjectVersion.txt", "6000")
        put(root, f"{game}/Library/cache.bin", blob(5, 9000))
    put(root, "web/package.json", "{}")
    put(root, "web/node_modules/x/index.js", blob(4))
    put(root, "Library/book.pdf", blob(7))
    scan = run(place(root))
    assert not of(scan, "twins") and not of(scan, "temp")
    assert sorted(g.title for g in scan.groups if g.kind == "made") == ["Dos/Library", "Uno/Library", "web/node_modules"]


def test_repeated_projects_are_only_shown(tmp_path):
    root = tmp_path / "x"
    for name in ("Juego", "Juego copia"):
        for i in range(5):
            put(root, f"{name}/src/{i}.cpp", blob(i))
        put(root, f"{name}/CMakeLists.txt", "project(x)")
    (g,) = [g for g in run(place(root)).groups if g.kind == "project"]
    assert g.entries == [] and len(g.folders) == 2


def test_junk(tmp_path):
    root = tmp_path / "x"
    put(root, "~$informe.docx", "x")
    put(root, "hoy.tmp", "x", time.time())
    put(root, "nada.txt", "")
    put(root, "Descargas/setup.exe", blob(1, 2 << 20))
    put(root, "Programas/tool.exe", blob(2, 2 << 20))
    (root / "vacia/otra").mkdir(parents=True)
    for n in ("Tarea.psd", "Tarea v2.psd"):
        put(root, f"U/{n}", "8BPS" + n * 500)
    import zipfile

    put(root, "libro/uno.txt", "uno")
    with zipfile.ZipFile(root / "libro.zip", "w") as z:
        z.writestr("uno.txt", "uno")
    with zipfile.ZipFile(root / "solo.zip", "w") as z:
        z.writestr("dos.txt", "dos")
    scan = run(place(root))
    assert of(scan, "temp") == [["~$informe.docx"]]
    assert of(scan, "zero") == [["nada.txt"]]
    assert of(scan, "installer") == [["Descargas/setup.exe"]]
    assert of(scan, "unpacked") == [["libro.zip"]]
    assert [g.title for g in scan.groups if g.kind == "empty"] == ["vacia"]
    assert len(of(scan, "versions")[0]) == 2
    remove.empty_folder(place(root), "vacia")
    assert not (root / "vacia").exists()
    with pytest.raises(remove.RefusedError):
        remove.empty_folder(place(root), "libro")


NAMES = [
    ("Informe final v2 (1)", "Informe", True), ("Capitulo 1", "Capitulo 2", False), ("Trabajo_v2.1", "trabajo", True),
    ("Capitulo 1", "Resumen 1", False), ("IMG_2045", "IMG_2046", False), ("copia de Notas", "Notas", True),
]


@pytest.mark.parametrize(("a", "b", "same"), NAMES)
def test_names_of_the_same_work(a, b, same):
    assert (base_name(a) == base_name(b)) is same


def test_clouds_that_do_not_speak_alike():
    drive = Entry("d", "Fotos/a.jpg", 100, 1, {"md5": "m", "sha256": "s"}, id=1)
    one = Entry("o", "Camara/a.jpg", 100, 1, {"quickxor": "q"}, id=2)
    other = Entry("o", "Camara/b.jpg", 100, 1, {"quickxor": "z"}, id=3)
    assert equal(drive, one) is None
    assert [([e.id for e in g], sure) for g, sure in twins([drive, one, other])] == [([1, 2], False)]
    here = Entry("l", "a.jpg", 100, 1, {"md5": "m", "quickxor": "q", "sha256": "s"}, id=4)
    ((group, sure),) = twins([drive, one, other, here])
    assert sure and {e.id for e in group} == {1, 2, 4}


def test_copies_in_a_cloud_next_to_another_that_speaks_differently():
    def e(source, name, kind, value, i):
        return Entry(source, name, 100, 1, {kind: value}, id=i)

    # Found by a simulation: the size of a Drive file hid two equal files of OneDrive.
    found = twins([e("d", "a.jpg", "md5", "m", 1), e("o", "x.jpg", "quickxor", "q", 2), e("o", "y.jpg", "quickxor", "q", 3)])
    assert [([x.id for x in g], sure) for g, sure in found] == [([2, 3], True)]
    # The same name in two clouds joins what each one has already proven.
    found = twins([e("d", "a.jpg", "md5", "m", 1), e("o", "a.jpg", "quickxor", "q", 2), e("o", "y.jpg", "quickxor", "q", 3), e("d", "a (1).jpg", "md5", "n", 4)])
    assert len(found) == 1 and {2, 3} < {x.id for x in found[0][0]} and not found[0][1]
    # Thousands of different files with the same name and size stay quick.
    start = time.perf_counter()
    assert twins([e("d", "index.html", "md5", str(i), i) for i in range(20000)]) == []
    assert time.perf_counter() - start < 5


@pytest.fixture
def cloud(tmp_path):
    """Two accounts made of folders, seen through the real rclone."""
    if not rclone.program():
        pytest.skip("rclone is not installed")
    for name in ("d", "o"):
        (tmp_path / name).mkdir()
        subprocess.run([*rclone._command("config", "create", name, "alias", f"remote={tmp_path / name}")], check=True, capture_output=True)
    return tmp_path, Source("d", "Drive", "account", "drive", "d"), Source("o", "One", "account", "onedrive", "o")


def test_accounts(cloud, monkeypatch):
    root, drive, one = cloud
    put(root / "d", "Fotos/a.jpg", blob(1))
    put(root / "o", "Camara/a.jpg", blob(1))
    put(root / "o", "Camara/engaño.jpg", blob(2))
    put(root / "d", "Otros/engaño.jpg", blob(3))
    real = rclone.listing
    only = {"drive": {"md5"}, "onedrive": {"quickxor"}}

    def speak(remote, service):
        for f in real(remote, "none"):
            yield {**f, "Hashes": {k: v for k, v in f["Hashes"].items() if k in only[service]}}

    monkeypatch.setattr(rclone, "listing", speak)
    monkeypatch.setattr(rclone, "SAFE", {})
    seen = rclone.stat
    monkeypatch.setattr(rclone, "stat", lambda r, p: (f := seen(r, p)) and {**f, "Hashes": {k: v for k, v in f["Hashes"].items() if k in only[{"d": "drive", "o": "onedrive"}[r]]}})
    scan = run(drive, one)
    assert not any(g.sure for g in scan.groups if g.kind == "twins")
    # They look the same by name and size. Only the ones that are the same can go.
    assert take(scan, "Camara/a.jpg", "Camara/engaño.jpg") == (["Camara/a.jpg"], ["not_equal"])
    assert (root / "o/Camara/engaño.jpg").exists() and not (root / "o/Camara/a.jpg").exists()


def test_the_answer_of_the_cloud_is_lost(cloud, monkeypatch):
    root, drive, _ = cloud
    for name in ("a.bin", "b.bin", "c.bin"):
        put(root / "d", name, blob(1))
    monkeypatch.setattr(rclone, "SAFE", {})
    scan = run(drive)

    def trash(remote, service, path):
        if path == "b.bin":
            (root / "d" / path).unlink()
        raise rclone.CloudError("offline")

    monkeypatch.setattr(rclone, "trash", trash)
    # One is already in the trash and the other one is still there.
    assert take(scan, "b.bin", "c.bin") == (["b.bin"], ["error: offline"])


def test_same_cloud_twice(cloud):
    root, drive, _ = cloud
    for i in range(6):
        put(root / "d", f"{i}.bin", blob(i))
    scan = run(place(root / "d", "l", "drive"), drive)
    assert scan.info["mirrors"] == [("l", "d")] and not of(scan, "twins")


def test_not_mine_and_no_trash(tmp_path):
    root = tmp_path / "x"
    put(root, "a.bin", blob(1))
    put(root, "b.bin", blob(1))
    scan = run(place(root))
    (i,) = ids(scan, "b.bin")
    scan.entries[i].mine = False
    assert take(scan, "b.bin")[1] == ["not_mine"]
    s = Source("q", "q", "account", "s3", "q")
    assert not s.can_trash
    with pytest.raises(rclone.CloudError):
        rclone.trash("q", "s3", "x")


def test_a_place_that_fails_is_left_out(tmp_path):
    root = tmp_path / "x"
    put(root, "a.bin", blob(1))
    scan = run(place(root), Source("o", "One", "account", "onedrive", "nope"))
    assert "o" in scan.errors and not scan.groups


def test_cannot_leave_its_folder(tmp_path):
    for bad in ("../x", "a/../../x"):
        with pytest.raises(ValueError):
            place(tmp_path).file(bad)


def scene(seed: int, size=(1600, 1200)) -> Image.Image:
    import random

    r = random.Random(seed)
    image = Image.new("RGB", size, tuple(r.randrange(90, 220) for _ in range(3)))
    d = ImageDraw.Draw(image)
    for _ in range(60):
        x, y, w, h = r.randrange(size[0]), r.randrange(size[1]), r.randrange(40, 500), r.randrange(40, 400)
        getattr(d, r.choice(["rectangle", "ellipse"]))((x, y, x + w, y + h), fill=tuple(r.randrange(256) for _ in range(3)))
    return image


def test_photos(tmp_path):
    root = tmp_path / "x"
    root.mkdir()
    for i in range(6):
        scene(i).save(root / f"f{i}.jpg", quality=92)
    scene(0).resize((800, 600)).save(root / "f0-chica.jpg", quality=60)
    scene(1).save(root / "f1.png")
    scene(1).filter(ImageFilter.GaussianBlur(6)).save(root / "f1-borrosa.jpg", quality=95)
    scene(7).filter(ImageFilter.GaussianBlur(9)).save(root / "movida.jpg", quality=95)
    Image.new("RGB", (900, 900), "white").save(root / "blanca1.bmp")
    Image.new("RGB", (900, 901), "white").save(root / "blanca2.bmp")
    scan = run(place(root))
    assert sorted(sorted(g) for g in of(scan, "photos")) == [["f0-chica.jpg", "f0.jpg"], ["f1-borrosa.jpg", "f1.jpg", "f1.png"]]
    best = {scan.entries[g.keep].path for g in scan.groups if g.kind == "photos"}
    assert "f0.jpg" in best and "f1-borrosa.jpg" not in best
    assert of(scan, "blurry") == [["movida.jpg"]]
    assert photos.look(b"not an image") is None


def test_second_time_reads_nothing(tmp_path, monkeypatch):
    root = tmp_path / "x"
    put(root, "a.bin", blob(1))
    put(root, "b.bin", blob(1))
    run(place(root))
    monkeypatch.setattr("criba.scan.of_stream", lambda _: pytest.fail("read again"))
    assert of(run(place(root)), "twins")


def test_files_only_in_the_cloud_are_not_opened(tmp_path, monkeypatch):
    root = tmp_path / "x"
    put(root, "a.bin", blob(1))
    put(root, "b/a.bin", blob(1))
    from criba import sources

    real = sources._folder

    def far(*args):
        for e in real(*args):
            e.cloud_only = True
            yield e

    monkeypatch.setattr(sources, "_folder", far)
    scan = run(place(root))
    assert all(not e.hashes for e in scan.entries.values())
    assert [g.sure for g in scan.groups] == [False]


def test_client_file():
    assert rclone.client_from('{"installed": {"client_id": "1.apps.googleusercontent.com", "client_secret": "s"}}')[1] == "s"
    for bad in ("", "{}", "[]", '{"installed": {"client_id": "x", "client_secret": "s"}}'):
        with pytest.raises(rclone.CloudError):
            rclone.client_from(bad)
    assert "abc123" not in rclone.explain("2026/12/26 10:00:00 ERROR : failed: token=abc123")


@pytest.mark.skipif(os.name != "nt", reason="the Recycle Bin of Windows")
def test_windows_recycle_bin(tmp_path):
    root = tmp_path / "x"
    put(root, "a.bin", blob(1))
    put(root, "copias/a.bin", blob(1))
    title = f"criba-{time.time_ns()}"
    put(root, f"{title}.txt", b"y" * 400)
    put(root, f"copias/{title}.txt", b"y" * 400)
    done, kept = take(run(place(root)), f"copias/{title}.txt")
    assert done and not kept and not (root / f"copias/{title}.txt").exists()
    script = "(New-Object -ComObject Shell.Application).Namespace(10).Items() | ForEach-Object { $_.Name }"
    names = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True, timeout=60).stdout
    assert title in names
