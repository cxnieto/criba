"""Folders of code. Their files repeat on purpose, and deleting one by one would break them."""

import re
from collections import defaultdict
from collections.abc import Iterable

from criba.sources import Entry

MARKS = {"package.json", "pyproject.toml", "cargo.toml", "cmakelists.txt", "go.mod", "pom.xml", "build.gradle", "composer.json", "requirements.txt"}
MARK_ENDS = (".sln", ".slnx", ".csproj", ".vcxproj", ".uproject")
MARK_FOLDERS = {".git", "projectsettings", "node_modules", ".venv"}

# What a program makes again by itself, and what has to be next to it to be sure.
MADE = {
    "node_modules": lambda near: "package.json" in near,
    "library": lambda near: {"assets", "projectsettings"} <= near,
    "temp": lambda near: {"assets", "projectsettings"} <= near,
    "obj": lambda near: {"assets", "projectsettings"} <= near or any(n.endswith(".csproj") for n in near),
    "logs": lambda near: {"assets", "projectsettings"} <= near,
    "__pycache__": lambda near: any(n.endswith(".py") for n in near),
    "target": lambda near: "cargo.toml" in near,
    ".gradle": lambda near: bool({"build.gradle", "build.gradle.kts", "settings.gradle"} & near),
    ".vs": lambda near: any(n.endswith((".sln", ".slnx")) for n in near) or "cmakelists.txt" in near,
    "deriveddatacache": lambda near: any(n.endswith(".uproject") for n in near),
    "intermediate": lambda near: any(n.endswith(".uproject") for n in near),
}


def contents(entries: Iterable[Entry]) -> dict[str, set[str]]:
    """What each folder has directly inside, in lower case."""
    inside: dict[str, set[str]] = defaultdict(set)
    for e in entries:
        parts = e.path.split("/")
        for i in range(len(parts)):
            inside["/".join(parts[:i])].add(parts[i].lower())
    return inside


def find(entries: list[Entry]) -> tuple[list[str], list[str]]:
    """The projects of a source and, inside or outside of them, the folders that can be made again."""
    inside = contents(entries)
    roots: list[str] = []
    made: list[str] = []
    for folder in sorted(inside, key=lambda f: (f.count("/"), f)):
        if any(folder.startswith(f"{m}/") or folder == m for m in made):
            continue
        parent, _, name = folder.rpartition("/")
        rule = MADE.get(name.lower())
        if folder and rule and rule(inside.get(parent, set())):
            made.append(folder)
            continue
        if folder and name.lower() in (".venv", "venv", "env") and "pyvenv.cfg" in inside[folder]:
            made.append(folder)
            continue
        if any(folder.startswith(f"{r}/") for r in roots):
            continue
        near = inside[folder]
        # The top of a source is never a project: one stray file there would hide everything.
        if folder and (near & (MARKS | MARK_FOLDERS) or any(n.endswith(MARK_ENDS) for n in near)):
            roots.append(folder)
    return roots, made


# A number alone does not count: "Chapter 1" and "Chapter 2" are different works.
WORDS = r"copia( de)?|copy( of)?|v(ersion)?[\s_.-]?\d+(\.\d+)*|final|definitiv[oa]|nuev[oa]|new|old|viej[oa]|corregid[oa]|revisad[oa]"
VERSION = re.compile(rf"[\s_.-]*\(\d+\)|(^|[\s_.-]+)({WORDS})(?=$|[\s_.-])", re.I)


def base_name(stem: str) -> str:
    """'Informe final v2 (1)' and 'Informe' are the same work."""
    before = None
    stem = stem.lower()
    while before != stem:
        before, stem = stem, VERSION.sub("", stem).strip(" _.-")
    return stem
