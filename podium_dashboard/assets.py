"""A milestone's assets, the documents its sheet lists (ADR 0016): what `podium.json` registers for it (its artifacts,
mock, brief, spec and ledger) plus the run dir's documents whose path names the milestone's id as a token (`M12-…`,
`recon-note-m12.md`, `mock/m12/`, never `m120`). Files of one stem in one folder are one asset with several formats,
html first; of names that differ only by a version or date suffix (`-v2`, `-2026-12-17`) only the newest stays."""
import os
import re
import threading
import time
from datetime import datetime, timezone

from podium_dashboard.state import Ambiguous, NotFound, find_milestone

DOCS = {".html", ".htm", ".md", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".pdf", ".egn", ".yml", ".yaml"}
BESIDE_HTML = {".json"}
SKIP_DIRS = {"node_modules", "repos", "worktrees", "fonts", "__pycache__", "dist", "build", "target", "venv"}
SKIP_PATHS = {"podium/log", "podium/stories", "podium/handoffs"}
SKIP_FILES = {"podium/artifact.html"}
MAX_DEPTH = 6
MAX_FILES = 20000
FRESH_SECONDS = 10
VERSION = re.compile(r"[-_.](?:v\d+|\d{4}-\d{2}-\d{2})$", re.I)
FORMAT_ORDER = {"html": 0, "htm": 0, "png": 1, "jpg": 1, "jpeg": 1, "gif": 1, "svg": 1, "pdf": 2}
KINDS = [("Event model", r"event[-_ ]?model"), ("Domain model", r"domain|\.egn\b"), ("Mock", r"mock"),
         ("Recon", r"recon|ledger|(?<![a-z])state(?![a-z])"), ("Report", r"finding|report|research"),
         ("Design", r"architect|sketch|design"), ("Spec", r"spec|(?<![a-z])tasks(?![a-z])|(?<![a-z])plans?(?![a-z])"), ("Brief", r"brief")]
PHASE_KINDS = {"mock": "Mock", "recon": "Recon", "architecture": "Design", "arch": "Design", "spec": "Spec", "sdd": "Spec",
               "stories": "Spec", "grill": "Spec", "gate": "Report", "verify": "Report", "brief": "Brief"}
KIND_ORDER = ["Mock", "Domain model", "Event model", "Design", "Report", "Spec", "Brief", "Recon", "Other"]
REGISTERED = {"mock": "mock", "brief": "brief", "spec": "spec", "archive": "recon"}

__all__ = ["Ambiguous", "NotFound", "kind_of", "of_milestone", "scan"]

_cache = {}
_lock = threading.Lock()


def kind_of(name, path, phase=None):
    """The asset's kind, from words in its name and path, else its phase: Mock, Domain model, Event model, Design,
    Report, Spec, Brief, Recon or Other."""
    text = f"{name or ''} {path or ''}".lower()
    found = next((kind for kind, pattern in KINDS if re.search(pattern, text)), None)
    return found or PHASE_KINDS.get(str(phase or "").lower(), "Other")


def split_name(path):
    """(folder, stem, extension) of a run-relative path; `a.egn.svg` is the stem `a`."""
    folder, base = os.path.split(path)
    if base.lower().endswith(".egn.svg"):
        return folder, base[:-8], ".egn.svg"
    stem, ext = os.path.splitext(base)
    return folder, stem, ext.lower()


def scan(root, limit=MAX_FILES, depth=MAX_DEPTH):
    """{run-relative path: mtime} of the run dir's documents, at most `depth` folders down and `limit` files looked at,
    outside tooling folders, hidden ones, old `superseded*` copies and the Podium's machine files."""
    found, seen = {}, 0
    for folder, dirs, files in os.walk(root):
        rel = os.path.relpath(folder, root)
        rel = "" if rel == "." else rel.replace(os.sep, "/")
        level = rel.count("/") + 1 if rel else 0
        dirs[:] = [] if level >= depth else sorted(
            d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS and not d.lower().startswith("superseded")
            and f"{rel}/{d}".lstrip("/") not in SKIP_PATHS)
        for name in sorted(files):
            seen += 1
            if seen > limit:
                return found
            path = f"{rel}/{name}".lstrip("/")
            if path in SKIP_FILES or split_name(name)[2] not in DOCS | BESIDE_HTML | {".egn.svg"}:
                continue
            try:
                found[path] = os.stat(os.path.join(root, path)).st_mtime
            except OSError:
                pass
    return found


def run_files(root):
    """scan(root), reused for FRESH_SECONDS: a sheet opened again soon doesn't walk the run dir again."""
    with _lock:
        at, files = _cache.get(root, (0, None))
        if files is None or time.monotonic() - at > FRESH_SECONDS:
            files = scan(root)
            _cache[root] = (time.monotonic(), files)
        return files


def names_milestone(path, mid):
    return mid.lower() in re.split(r"[^a-z0-9]+", path.lower())


def resolve(root, path):
    """(run-relative path, mtime or None) of a registered path: as given, else under podium/; a folder is its
    index.html; a `../` path may reach the repo the run dir sits in."""
    clean = re.sub(r"^(\./)+", "", path.strip())
    for candidate in (clean, f"podium/{clean}"):
        full = os.path.realpath(os.path.join(root, candidate))
        if os.path.isdir(full):
            full, candidate = os.path.join(full, "index.html"), candidate.rstrip("/") + "/index.html"
        if os.path.isfile(full):
            return candidate, os.stat(full).st_mtime
    return clean, None


def registered(root, m):
    """The milestone's registered documents as entries {path, name, phase, mtime}, first of each path only."""
    items = [(a.get("path"), a.get("name") or a.get("label"), a.get("phase")) for a in m.get("artifacts") or [] if isinstance(a, dict)]
    for field, phase in REGISTERED.items():
        value = m.get(field)
        items.append((value.get("path") if isinstance(value, dict) else value, None, phase))
    entries = {}
    for path, name, phase in items:
        if not isinstance(path, str) or not path.strip():
            continue
        rel, mtime = resolve(root, path)
        if rel.endswith("/") or (mtime is None and os.path.isdir(os.path.join(root, rel))):
            continue
        entries.setdefault(rel, {"path": rel, "name": name if isinstance(name, str) and name.strip() else None,
                                 "phase": phase if isinstance(phase, str) else None, "mtime": mtime})
    return entries


def plain_name(path):
    folder, stem, _ = split_name(path)
    stem = VERSION.sub("", stem)
    if stem.lower() == "index" and folder:
        stem = folder.rsplit("/", 1)[-1]
    return re.sub(r"[-_]+", " ", stem).strip() or path


def iso(mtime):
    return datetime.fromtimestamp(mtime, timezone.utc).isoformat() if mtime is not None else None


def asset_of(members):
    """One asset of a stem group's entries: the newest version's files as its formats."""
    newest = max(members, key=lambda e: e["mtime"] or 0)
    stem = split_name(newest["path"])[1]
    kept = [e for e in members if split_name(e["path"])[1] == stem]
    kept.sort(key=lambda e: (FORMAT_ORDER.get(split_name(e["path"])[2].lstrip("."), 3), e["path"]))
    named = next((e for e in kept if e["name"]), None) or next((e for e in members if e["name"]), None)
    phase = next((e["phase"] for e in kept + members if e["phase"]), None)
    name = named["name"] if named else plain_name(kept[0]["path"])
    mtimes = [e["mtime"] for e in kept if e["mtime"] is not None]
    return {"name": name, "kind": kind_of(name, kept[0]["path"], phase), "path": kept[0]["path"],
            "modified": iso(max(mtimes)) if mtimes else None, "exists": bool(mtimes),
            "registered": any(e.get("registered") for e in members),
            "formats": [{"path": e["path"], "format": split_name(e["path"])[2].lstrip("."), "exists": e["mtime"] is not None} for e in kept]}


def of_milestone(root, data, ref, files=None):
    """The assets of the milestone `ref` names, by kind then newest first. Raises NotFound or Ambiguous."""
    m = find_milestone(data, ref)
    files = run_files(root) if files is None else files
    entries = {path: {**e, "registered": True} for path, e in registered(root, m).items()}
    for path, mtime in files.items():
        if path not in entries and names_milestone(path, str(m.get("id", ""))):
            entries[path] = {"path": path, "name": None, "phase": None, "mtime": mtime, "registered": False}
    stems = {(split_name(p)[0], split_name(p)[1]) for p in entries if split_name(p)[2] in (".html", ".htm")}
    groups = {}
    for path, e in entries.items():
        folder, stem, ext = split_name(path)
        if ext in BESIDE_HTML and not e["registered"] and (folder, stem) not in stems:
            continue
        groups.setdefault((folder, VERSION.sub("", stem).lower()), []).append(e)
    found = [asset_of(members) for members in groups.values()]
    found.sort(key=lambda a: a["modified"] or "", reverse=True)
    found.sort(key=lambda a: KIND_ORDER.index(a["kind"]))
    return found
