"""Bounded Windows-safe ZIP packages and verified bundled-decoder 7z packages."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import zipfile


class UpdateError(ValueError):
    """A release package is invalid or cannot be handled safely."""


MANIFEST_NAME = "update-manifest.json"
MAX_FILES = 10_000
MAX_FILE_BYTES = 512 * 1024 * 1024
MAX_TOTAL_BYTES = 2 * 1024 * 1024 * 1024
MAX_MANIFEST_BYTES = 8 * 1024 * 1024
_CHUNK = 1024 * 1024
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_VERSION = re.compile(
    r"[vV]?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:[.-](alpha|beta|bate|rc)(?:\.(0|[1-9][0-9]*))?)?\Z"
)
_DATA_NAMES = frozenset({
    "preconfig.json", "configs", "music_kits", "imported", "thumbnails",
    "cs2toolkit_data_path.txt", "cs2toolkit", "release_endpoints.local.json",
    "update-cache", "install-plan.json", "install-result.json", "installed.json", "pending.json",
    "local-test-build.json",
})
_RESERVED = {"con", "prn", "aux", "nul", "clock$", "conin$", "conout$"}
_RESERVED.update(f"{prefix}{number}" for prefix in ("com", "lpt") for number in "123456789¹²³")


def version_key(value: str) -> tuple:
    """Compare numeric releases; historical 'bate' means beta."""
    match = _VERSION.fullmatch(value) if isinstance(value, str) and len(value) <= 128 else None
    if match is None:
        raise UpdateError("Invalid release version")
    major, minor, patch, channel, number = match.groups()
    rank = {"alpha": 0, "beta": 1, "bate": 1, "rc": 2, None: 3}[channel]
    return int(major), int(minor), int(patch), rank, int(number or 0)


def safe_relative(value: str) -> str:
    """Require one unambiguous relative path on both Windows and POSIX."""
    if (not isinstance(value, str) or not value or "\\" in value
            or any(ord(char) < 32 or char in '<>:"|?*' for char in value)):
        raise UpdateError("Unsafe package path")
    for part in value.split("/"):
        if (not part or part in (".", "..") or part.endswith((".", " "))
                or part.split(".", 1)[0].casefold() in _RESERVED):
            raise UpdateError("Unsafe package path")
    return value


def _managed_path(value):
    value = safe_relative(value)
    for part in value.split("/"):
        folded = part.casefold()
        if (folded in _DATA_NAMES or folded.startswith(".cs2toolkit-update-")
                or re.search(r"\.(?:log|jsonl)(?:\.|$)", folded)):
            raise UpdateError("Update packages cannot contain user data or updater state")
    return value


class _PathRegistry:
    """Detect file/directory conflicts and Windows case aliases, including parents."""
    def __init__(self):
        self.paths = {}

    def add(self, path, directory=False):
        parts = safe_relative(path).split("/")
        for count in range(1, len(parts) + 1):
            name = "/".join(parts[:count])
            item = (name, directory or count < len(parts))
            previous = self.paths.setdefault(name.casefold(), item)
            if previous != item:
                raise UpdateError("Case collision or file/directory conflict in package")


def _no_links(path):
    """lstat every existing component so junctions cannot redirect package I/O."""
    path = Path(os.path.abspath(path))
    for component in reversed((path, *path.parents)):
        try:
            info = component.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise UpdateError("Symlinks and reparse points are not allowed")
    return path


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with Path(path).open("rb") as stream:
            for chunk in iter(lambda: stream.read(_CHUNK), b""):
                digest.update(chunk)
    except OSError as error:
        raise UpdateError("Cannot read package file") from error
    return digest.hexdigest()


def _atomic_bytes(path, data):
    path = _no_links(path)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", dir=path.parent, prefix=".update-", delete=False) as out:
            temporary = Path(out.name)
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        _no_links(path)
        os.replace(temporary, path)
    except OSError as error:
        raise UpdateError("Cannot write update metadata") from error
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def atomic_json(path: Path, value: dict):
    """Publish complete UTF-8 JSON using a temporary file in the same directory."""
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
    _atomic_bytes(path, (data + "\n").encode("utf-8"))


def _build_id(manifest):
    metadata = {key: manifest[key] for key in ("version", "entrypoint", "runtime_entrypoint", "files")}
    data = json.dumps(metadata, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _validate_manifest(manifest):
    required = {"schema", "version", "entrypoint", "runtime_entrypoint", "files", "build_id"}
    if (not isinstance(manifest, dict) or set(manifest) != required
            or type(manifest["schema"]) is not int or manifest["schema"] != 1):
        raise UpdateError("Unsupported update manifest schema")
    version_key(manifest["version"])
    files = manifest["files"]
    if not isinstance(files, dict) or not 1 <= len(files) <= MAX_FILES:
        raise UpdateError("Invalid package file count")
    registry = _PathRegistry()
    registry.add(MANIFEST_NAME)
    for name, digest in files.items():
        _managed_path(name)
        if name.casefold() == MANIFEST_NAME or not isinstance(digest, str) or not _HASH.fullmatch(digest):
            raise UpdateError("Invalid managed file hash")
        registry.add(name)
    for key in ("entrypoint", "runtime_entrypoint"):
        entry = _managed_path(manifest[key])
        if not entry.lower().endswith(".exe") or entry not in files:
            raise UpdateError("Package entrypoints must be listed executable files")
    build_id = manifest["build_id"]
    if not isinstance(build_id, str) or not _HASH.fullmatch(build_id) or build_id != _build_id(manifest):
        raise UpdateError("Manifest build identity does not match")
    return manifest


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise UpdateError("Duplicate JSON object key")
        result[key] = value
    return result


def _parse_manifest(data):
    if len(data) > MAX_MANIFEST_BYTES:
        raise UpdateError("Update manifest is too large")
    try:
        manifest = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_object)
    except (ValueError, UnicodeError, RecursionError) as error:
        raise UpdateError("Invalid update manifest JSON") from error
    return _validate_manifest(manifest)


def _regular_file(path):
    path = _no_links(path)
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_BYTES:
        raise UpdateError("Invalid or oversized package file")
    return info


def write_package_manifest(root: Path, version: str, entrypoint: str,
                           runtime_entrypoint: str | None = None) -> dict:
    root = _no_links(root)
    version_key(version)
    entrypoint = _managed_path(entrypoint)
    runtime_entrypoint = entrypoint if runtime_entrypoint is None else _managed_path(runtime_entrypoint)
    registry, files, total = _PathRegistry(), {}, 0
    try:
        if not root.is_dir():
            raise UpdateError("Package root is not a directory")
        for directory, dirs, names in os.walk(root, followlinks=False):
            for name in sorted(dirs + names):
                path = _no_links(Path(directory) / name)
                relative = path.relative_to(root).as_posix()
                registry.add(relative, path.is_dir())
                if relative == MANIFEST_NAME:
                    continue
                _managed_path(relative)
                if path.is_dir():
                    continue
                total += _regular_file(path).st_size
                if len(files) >= MAX_FILES or total > MAX_TOTAL_BYTES:
                    raise UpdateError("Package exceeds update size limits")
                files[relative] = file_sha256(path)
        manifest = {"schema": 1, "version": version, "entrypoint": entrypoint,
                    "runtime_entrypoint": runtime_entrypoint, "files": dict(sorted(files.items()))}
        manifest["build_id"] = _build_id(manifest)
        _validate_manifest(manifest)
        atomic_json(root / MANIFEST_NAME, manifest)
        return manifest
    except OSError as error:
        raise UpdateError("Cannot inspect package tree") from error


def load_manifest(root: Path) -> dict:
    root = _no_links(root)
    try:
        path = _no_links(root / MANIFEST_NAME)
        if path.stat().st_size > MAX_MANIFEST_BYTES:
            raise UpdateError("Update manifest is too large")
        manifest = _parse_manifest(path.read_bytes())
        total = 0
        for name, digest in manifest["files"].items():
            path = root / name
            total += _regular_file(path).st_size
            if total > MAX_TOTAL_BYTES or file_sha256(path) != digest:
                raise UpdateError("Package file verification failed")
        return manifest
    except OSError as error:
        raise UpdateError("Cannot load update manifest") from error


def _archive_entries(archive):
    entries, registry, total = {}, _PathRegistry(), 0
    infos = archive.infolist()
    if len(infos) > MAX_FILES * 2 + 1:
        raise UpdateError("Too many archive entries")
    for info in infos:
        original = info.orig_filename
        directory = info.is_dir()
        name = safe_relative(original[:-1] if directory else original)
        mode = info.external_attr >> 16
        kind = stat.S_IFMT(mode)
        if (info.flag_bits & 1 or kind not in (0, stat.S_IFREG, stat.S_IFDIR)
                or info.external_attr & 0x400 or (kind == stat.S_IFDIR and not directory)):
            raise UpdateError("Archive contains links, special files, or encrypted entries")
        if name.casefold() in entries:
            raise UpdateError("Duplicate archive entry")
        registry.add(name, directory)
        entries[name.casefold()] = (name, info)
        if not directory:
            total += info.file_size
            if (info.file_size > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES
                    or (info.file_size > _CHUNK and info.file_size > max(1, info.compress_size) * 1000)):
                raise UpdateError("Archive exceeds update extraction limits")
    files = {name: info for name, info in entries.values() if not info.is_dir()}
    if len(files) > MAX_FILES + 1:
        raise UpdateError("Too many archive files")
    candidates = [name for name in files if name.split("/")[-1].casefold() == MANIFEST_NAME]
    if len(candidates) != 1:
        raise UpdateError("Archive must contain exactly one update manifest")
    manifest_name = candidates[0]
    parts = manifest_name.split("/")
    if len(parts) > 2 or parts[-1] != MANIFEST_NAME:
        raise UpdateError("Manifest must be at the package root")
    prefix = parts[0] + "/" if len(parts) == 2 else ""
    if prefix and any(name != prefix[:-1] and not name.startswith(prefix) for name, _ in entries.values()):
        raise UpdateError("Archive files do not share one package root")
    info = files[manifest_name]
    if info.file_size > MAX_MANIFEST_BYTES:
        raise UpdateError("Update manifest is too large")
    manifest = _parse_manifest(archive.read(info))
    managed = {name[len(prefix):]: info for name, info in files.items() if name != manifest_name}
    if set(managed) != set(manifest["files"]):
        raise UpdateError("Archive contents differ from manifest")
    expected_dirs = set()
    for name in manifest["files"]:
        parts = name.split("/")
        expected_dirs.update("/".join(parts[:count]) for count in range(1, len(parts)))
    for name, info in entries.values():
        if info.is_dir() and name != prefix[:-1]:
            relative = name[len(prefix):]
            _managed_path(relative)
            if relative not in expected_dirs:
                raise UpdateError("Unlisted directory in update archive")
    return prefix, manifest, managed


def extract_verified_archive(archive: Path, dest: Path, expected_version: str,
                             expected_sha256: str) -> tuple[Path, dict]:
    """Verify a ZIP/7z and manifest, then extract only into an empty dest."""
    if not isinstance(expected_sha256, str) or not _HASH.fullmatch(expected_sha256):
        raise UpdateError("A valid archive SHA-256 is required")
    if file_sha256(archive) != expected_sha256:
        raise UpdateError("Archive SHA-256 does not match")
    expected_key = version_key(expected_version)
    with Path(archive).open('rb') as stream:signature=stream.read(6)
    if signature==b'7z\xbc\xaf\x27\x1c':
        from .sevenzip import extract_sevenzip
        return extract_sevenzip(Path(archive),dest,expected_key)
    destination = _no_links(dest)
    created = False
    try:
        with zipfile.ZipFile(archive) as source:
            prefix, manifest, files = _archive_entries(source)
            if version_key(manifest["version"]) != expected_key:
                raise UpdateError("Archive version does not match release")
            if destination.exists():
                if not destination.is_dir() or any(destination.iterdir()):
                    raise UpdateError("Extraction destination must be empty")
            else:
                if not destination.parent.is_dir():
                    raise UpdateError("Extraction destination parent must exist")
                destination.mkdir()
            created = True
            root = destination / prefix[:-1] if prefix else destination
            root.mkdir(exist_ok=True)
            total = 0
            for name, info in files.items():
                target = _no_links(root / name)
                target.parent.mkdir(parents=True, exist_ok=True)
                digest, size = hashlib.sha256(), 0
                with source.open(info) as incoming, target.open("xb") as outgoing:
                    for chunk in iter(lambda: incoming.read(_CHUNK), b""):
                        size += len(chunk)
                        total += len(chunk)
                        if size > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES or size > info.file_size:
                            raise UpdateError("Archive exceeds update extraction limits")
                        digest.update(chunk)
                        outgoing.write(chunk)
                if size != info.file_size or digest.hexdigest() != manifest["files"][name]:
                    raise UpdateError("Extracted file SHA-256 does not match")
            # Publish the manifest only after every managed byte has been checked.
            atomic_json(root / MANIFEST_NAME, manifest)
            return root, manifest
    except (OSError, ValueError, zipfile.BadZipFile, RuntimeError, EOFError, NotImplementedError) as error:
        if created:
            for child in destination.iterdir():
                if child.is_dir() and not child.is_symlink():
                    shutil.rmtree(child)
                else:
                    child.unlink()
        if isinstance(error, UpdateError):
            raise
        raise UpdateError("Cannot verify or extract update archive") from error


def validate_installed(install_root: Path, manifest: dict, entry_alias: str | None = None) -> bool:
    """Read-only integrity check; a renamed outer launcher remains a valid install."""
    try:
        _validate_manifest(manifest)
        root = _no_links(install_root)
        alias = manifest["entrypoint"] if entry_alias is None else _managed_path(entry_alias)
        if not alias.lower().endswith(".exe"):
            return False
        if (alias.casefold() != manifest["entrypoint"].casefold()
                and alias.casefold() in {name.casefold() for name in manifest["files"]}):
            return False
        total = 0
        for name, digest in manifest["files"].items():
            path = root / (alias if name == manifest["entrypoint"] else name)
            total += _regular_file(path).st_size
            if total > MAX_TOTAL_BYTES or file_sha256(path) != digest:
                return False
        return True
    except (UpdateError, OSError, TypeError, KeyError):
        return False


def write_release_descriptor(archive: Path, manifest: dict) -> Path:
    _validate_manifest(manifest)
    archive = Path(archive)
    safe_relative(archive.name)
    digest = file_sha256(archive)
    descriptor = archive.with_name(archive.name+'.update.json') if archive.suffix.lower()=='.7z' else archive.with_suffix('.update.json')
    atomic_json(descriptor, {"schema": 1, "version": manifest["version"], "archive": archive.name,
                             "sha256": digest, "build_id": manifest["build_id"]})
    _atomic_bytes(archive.with_name(archive.name + ".sha256"),
                  (digest + "  " + archive.name + "\n").encode("utf-8"))
    return descriptor


def write_release_volumes(archive: Path, manifest: dict, volume_bytes: int) -> Path:
    """Split a verified ZIP/7z byte stream; publish its descriptor last."""
    _validate_manifest(manifest)
    archive = _no_links(archive)
    safe_relative(archive.name)
    size = _regular_file(archive).st_size
    if (archive.suffix.lower() not in ('.zip', '.7z') or type(volume_bytes) is not int
            or not 0 < volume_bytes <= 100*1024*1024 or not 0 < size <= 1024*1024*1024):
        raise UpdateError('Invalid release volume size or archive format')
    count = (size + volume_bytes - 1)//volume_bytes
    if count > 128:
        raise UpdateError('Too many release volumes')
    if count == 1:
        return write_release_descriptor(archive, manifest)
    parts = []
    complete_digest = hashlib.sha256()
    with archive.open('rb') as incoming:
        for index in range(1, count+1):
            target = _no_links(archive.with_name(archive.name+f'.{index:03d}'))
            digest = hashlib.sha256()
            remaining = min(volume_bytes, size-(index-1)*volume_bytes)
            part_size = remaining
            handle, temporary = tempfile.mkstemp(prefix=target.name+'.tmp-', dir=archive.parent)
            try:
                with os.fdopen(handle, 'wb') as output:
                    while remaining:
                        chunk = incoming.read(min(_CHUNK, remaining))
                        if not chunk:
                            raise UpdateError('Archive changed during volume creation')
                        output.write(chunk);digest.update(chunk);complete_digest.update(chunk)
                        remaining -= len(chunk)
                os.replace(temporary, target)
            finally:
                Path(temporary).unlink(missing_ok=True)
            parts.append(dict(name=target.name, size=part_size, sha256=digest.hexdigest()))
        if incoming.read(1):
            raise UpdateError('Archive grew during volume creation')
    digest = file_sha256(archive)
    if digest != complete_digest.hexdigest():
        raise UpdateError('Archive changed while hashing release volumes')
    descriptor = archive.with_name(archive.name+'.update.json') if archive.suffix.lower()=='.7z' else archive.with_suffix('.update.json')
    info = dict(schema=1, version=manifest['version'], archive=archive.name,
                sha256=digest, build_id=manifest['build_id'], size=size, parts=parts)
    _atomic_bytes(archive.with_name(archive.name+'.sha256'), (digest+'  '+archive.name+'\n').encode('utf-8'))
    atomic_json(descriptor, info)
    return descriptor
