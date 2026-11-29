"""Prepare a data-only handoff to an independent, hidden Windows installer."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import uuid
from .package import _managed_path, atomic_json, load_manifest


_SHA256 = re.compile(r"[0-9a-fA-F]{64}\Z")
_RESERVED = re.compile(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?\Z", re.I)
_DATA_CONTAINERS = {"configs", "music_kits", "imported", "thumbnails", "redirects"}


def _relative(value: str) -> str:
    _managed_path(value)
    if not isinstance(value, str) or not value or "\\" in value:
        raise ValueError("Expected a canonical relative program path")
    parts = value.split("/")
    for part in parts:
        if (part in ("", ".", "..") or part[-1:] in (" ", ".")
                or any(ord(char) < 32 or char in '<>:"|?*' for char in part)
                or _RESERVED.fullmatch(part)):
            raise ValueError("Unsafe program path")
    return value


def _absolute(value: Path, *, directory: bool = False) -> Path:
    path = Path(os.path.abspath(value))
    # resolve() alone would conceal junctions. Reject them before resolving.
    for part in (path, *path.parents):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("Reparse points are not allowed in update paths")
    if directory and not path.is_dir():
        raise ValueError("Update directory does not exist")
    return path.resolve()


def _inside(path: Path, root: Path, *, equal: bool = False) -> bool:
    return (equal and path == root) or root in path.parents


def _protected(relative: str, root: Path, cache: Path, data: Path) -> bool:
    parts = relative.lower().split("/")
    filename = parts[-1]
    target = root.joinpath(*relative.split("/"))
    return (any(part in _DATA_CONTAINERS for part in parts)
            or filename == "preconfig.json"
            or filename.endswith((".log", ".jsonl", ".redirect"))
            or "redirect" in filename
            or _inside(target, cache, equal=True)
            or (data != root and _inside(data, root) and _inside(target, data, equal=True)))


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024*1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _target(root: Path, relative: str) -> Path:
    path = _absolute(root.joinpath(*_relative(relative).split("/")))
    if not _inside(path, root):
        raise ValueError("Program path escapes the installation")
    if path.exists() and not path.is_file():
        raise ValueError("A program file collides with a directory")
    # Detect a file used as a parent before the transaction starts.
    for parent in path.parents:
        if parent == root:
            break
        if parent.exists() and not parent.is_dir():
            raise ValueError("A program directory collides with a file")
    return path


def create_install_plan(install_root: Path, stage_root: Path, manifest: dict,
                        entrypoint_alias: str, cache_root: Path, archive_sha256: str,
                        data_dir: Path, process_executable: Path, pid: int) -> Path:
    """Validate a staged package and write a cache-local installer handoff.

    A verified stage already inside the cache is reused. External fixture/staging
    trees are copied to a private cache stage, so the helper never needs app files
    (including its own script) after the old process exits.
    """
    root = _absolute(install_root, directory=True)
    stage = _absolute(stage_root, directory=True)
    cache = _absolute(cache_root)
    data = _absolute(data_dir)
    executable = _absolute(process_executable)
    if root == cache or _inside(root, cache) or stage == cache or root == stage or _inside(root, stage):
        raise ValueError("Installation, cache and staging directories overlap unsafely")
    if not isinstance(pid, int) or isinstance(pid, bool) or not 0 < pid <= 2147483647:
        raise ValueError("Invalid application process id")
    if not isinstance(archive_sha256, str) or not _SHA256.fullmatch(archive_sha256):
        raise ValueError("Invalid verified archive SHA-256")
    if (not isinstance(manifest, dict) or manifest.get("schema") != 1
            or any(not isinstance(manifest.get(key), str) or not manifest[key]
                   for key in ("version", "build_id", "entrypoint", "runtime_entrypoint"))
            or not isinstance(manifest.get("files"), dict) or not manifest["files"]):
        raise ValueError("Invalid update manifest")
    entry = _relative(manifest["entrypoint"])
    runtime = _relative(manifest["runtime_entrypoint"])
    alias = _relative(entrypoint_alias)
    if not alias.lower().endswith(".exe"):
        raise ValueError("The application entrypoint must be an executable")
    records = []
    seen_sources: set[str] = set()
    seen_targets: set[str] = set()
    for source, checksum in manifest["files"].items():
        source = _relative(source)
        target = alias if source == entry else source
        if (source.lower() in seen_sources or target.lower() in seen_targets
                or source.lower() == "update-manifest.json"
                or _protected(target, root, cache, data)):
            raise ValueError("Duplicate or protected update path")
        if not isinstance(checksum, str) or not _SHA256.fullmatch(checksum):
            raise ValueError("Invalid file SHA-256")
        seen_sources.add(source.lower())
        seen_targets.add(target.lower())
        staged = _target(stage, source)
        _target(root, target)
        if not staged.is_file() or _sha(staged) != checksum.lower():
            raise ValueError("Staged program file failed SHA-256 verification")
        records.append({"source": source, "target": target, "sha256": checksum.lower()})
    if entry not in manifest["files"] or runtime not in manifest["files"]:
        raise ValueError("Manifest entrypoints must be listed program files")
    # A file cannot also be a parent directory, including after alias mapping.
    for paths in (seen_sources, seen_targets):
        for path in paths:
            if any("/".join(path.split("/")[:index]) in paths
                   for index in range(1, len(path.split("/")))):
                raise ValueError("Conflicting file and directory paths")
    manifest_path = _target(stage, "update-manifest.json")
    if load_manifest(stage) != manifest:
        raise ValueError("Staged manifest does not match verified metadata")
    manifest_sha = _sha(manifest_path)
    _target(root, "update-manifest.json")
    cache.mkdir(parents=True, exist_ok=True)
    cache = _absolute(cache, directory=True)
    if not _inside(stage, cache):
        snapshot = cache / ("install-stage-" + uuid.uuid4().hex)
        snapshot.mkdir()
        for relative in [record["source"] for record in records] + ["update-manifest.json"]:
            source = _target(stage, relative)
            destination = snapshot.joinpath(*relative.split("/"))
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, destination)
        stage = snapshot
    # Only paths derived here may be written by the helper, never shell text.
    records.append({"source": "update-manifest.json", "target": "update-manifest.json",
                    "sha256": manifest_sha})
    plan = {"schema": 1, "install_root": str(root), "stage_root": str(stage),
            "cache_root": str(cache), "data_dir": str(data), "entrypoint_alias": alias,
            "process_executable": str(executable), "pid": pid,
            "version": manifest["version"], "build_id": manifest["build_id"],
            "archive_sha256": archive_sha256.lower(), "files": records,
            "backup_root": str(cache / ("install-backup-" + uuid.uuid4().hex)),
            "script_path": str(cache / "apply_update.ps1"),
            "status_path": str(cache / "install-result.json"),
            "receipt_path": str(cache / "installed.json"),
            "pending_path": str(cache / "pending.json")}
    plan_path = cache / "install-plan.json"
    atomic_json(plan_path, plan)
    return plan_path


def prepare_install_helpers(plan_path: Path) -> tuple[Path, Path]:
    """Copy trusted installer and notification code out of the runtime being updated."""
    plan_path = _absolute(plan_path)
    plan = json.loads(plan_path.read_text(encoding="utf-8-sig"))
    cache = _absolute(Path(plan["cache_root"]), directory=True)
    if plan_path != cache / "install-plan.json":
        raise ValueError("Installer plan must live in its cache")
    script = _absolute(cache / "apply_update.ps1")
    if Path(plan["script_path"]) != script:
        raise ValueError("Invalid independent installer script path")
    shutil.copyfile(Path(__file__).with_name("apply_update.ps1"), script)
    notice = _absolute(cache / "update_notice.ps1")
    shutil.copyfile(Path(__file__).with_name("update_notice.ps1"), notice)
    return script, plan_path


def launch_install(plan_path: Path) -> subprocess.Popen:
    """Launch an independent installer in a hidden window, with STA for Windows UI."""
    script, plan_path = prepare_install_helpers(plan_path)
    return subprocess.Popen([
        "powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-STA",
        "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", str(script),
        "-PlanPath", str(plan_path),
    ], creationflags=subprocess.CREATE_NO_WINDOW, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
