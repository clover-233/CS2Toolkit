"""Update package tests use only named temporary trees and local ZIP fixtures."""
import hashlib
import importlib
import json
from pathlib import Path
import stat
import tempfile
import unittest
import warnings
import zipfile
from unittest.mock import patch


def fixture_manifest(files=None, version="1.6.0", entrypoint="Toolkit.exe",
                     runtime_entrypoint=None):
    files = files if files is not None else {"Toolkit.exe": b"outer"}
    metadata = {
        "version": version,
        "entrypoint": entrypoint,
        "runtime_entrypoint": runtime_entrypoint or entrypoint,
        "files": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
    }
    build_id = hashlib.sha256(json.dumps(metadata, sort_keys=True, ensure_ascii=False,
                                        separators=(",", ":")).encode("utf-8")).hexdigest()
    return {"schema": 1, **metadata, "build_id": build_id}


class UpdatePackageTests(unittest.TestCase):
    def setUp(self):
        try:
            self.package = importlib.import_module("app.updates.package")
        except ImportError:
            self.fail("The update package API has not been implemented")
        self.temp = tempfile.TemporaryDirectory(prefix="cs2-update-package-tests-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def package_tree(self, files=None):
        files = files if files is not None else {"Toolkit.exe": b"outer"}
        root = self.root / "built-package"
        root.mkdir()
        for name, data in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        return root

    def archive(self, files=None, manifest=None, prefix="", extras=()):
        files = files if files is not None else {"Toolkit.exe": b"outer"}
        manifest = manifest if manifest is not None else fixture_manifest(files)
        archive = self.root / "release.zip"
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as out:
                for name, data in files.items():
                    out.writestr(prefix + name, data)
                if manifest is not False:
                    out.writestr(prefix + "update-manifest.json",
                                 json.dumps(manifest, ensure_ascii=False).encode("utf-8"))
                for name, data in extras:
                    out.writestr(name, data)
        return archive

    def extract(self, archive, **kwargs):
        kwargs.setdefault("expected_sha256", hashlib.sha256(archive.read_bytes()).hexdigest())
        kwargs.setdefault("expected_version", "v1.6.0")
        return self.package.extract_verified_archive(archive, self.root / "extracted", **kwargs)

    def test_numeric_and_prerelease_version_order(self):
        key = self.package.version_key
        ordered = ["1.5.4.bate", "1.6.0-alpha", "1.6.0-alpha.2", "1.6.0-beta",
                   "1.6.0.bate.3", "1.6.0-rc", "v1.6.0", "1.9.0", "1.10.0"]
        self.assertEqual(sorted(reversed(ordered), key=key), ordered)
        self.assertEqual(key("1.6.0-beta.3"), key("1.6.0.bate.3"))
        self.assertEqual(key("v1.6.0"), key("1.6.0"))
        for value in ("", "1.6", "1.6.0.1", "1.6.0-garbage", "1.6.0-rc.x",
                      "1.6.0\n", "01.6.0", "1.6.0+abc", None):
            with self.subTest(value=value), self.assertRaises(self.package.UpdateError):
                key(value)

    def test_safe_relative_keeps_utf8_and_rejects_windows_path_aliases(self):
        safe = self.package.safe_relative
        self.assertEqual(safe("runtime/资源/说明.json"), "runtime/资源/说明.json")
        for name in ("", ".", "..", "../bad", "a/../bad", "/abs", "C:/bad", "C:bad",
                     "//server/share", "a\\b", "a//b", "a/./b", "a/", "file:stream",
                     "a\0b", "CON", "con.txt", "aux.dll", "LPT1.exe", "COM9", "NUL",
                     "folder /a", "folder./a", "a ", "a.", 'bad?name', "a\nb"):
            with self.subTest(name=name), self.assertRaises(self.package.UpdateError):
                safe(name)

    def test_manifest_supports_nuitka_and_deterministic_rebuilds(self):
        files = {"Toolkit.exe": b"outer", "runtime/Toolkit.exe": b"runtime",
                 "runtime/资源.json": "中文".encode(), "runtime/help.txt": b"help",
                 "runtime/module.pyd": b"module", "runtime/qt.dll": b"dll"}
        root = self.package_tree(files)
        manifest = self.package.write_package_manifest(root, "1.6.0", "Toolkit.exe",
                                                       "runtime/Toolkit.exe")
        self.assertEqual(manifest, fixture_manifest(files, runtime_entrypoint="runtime/Toolkit.exe"))
        self.assertEqual(self.package.load_manifest(root), manifest)
        self.assertEqual(self.package.write_package_manifest(root, "1.6.0", "Toolkit.exe",
                                                             "runtime/Toolkit.exe"), manifest)
        self.assertNotIn("update-manifest.json", manifest["files"])
        (root / "runtime/qt.dll").write_bytes(b"changed")
        changed = self.package.write_package_manifest(root, "1.6.0", "Toolkit.exe",
                                                      "runtime/Toolkit.exe")
        self.assertNotEqual(changed["build_id"], manifest["build_id"])

    def test_manifest_rejects_data_and_leaves_original_bytes(self):
        protected = ["preconfig.json", "CONFIGS/a.zip", "music_kits/a.wav", "imported/a.mp4",
                     "thumbnails/a.png", "cs2toolkit_data_path.txt", "flashfix-events.jsonl",
                     "app.log", "app.log.1", "CS2Toolkit/a.dat", "release_endpoints.local.json",
                     "update-cache/a", "installed.json", "install-plan.json", "pending.json",
                     ".cs2toolkit-update-backup/a"]
        for index, name in enumerate(protected):
            with self.subTest(name=name):
                root = self.root / f"data-protection-{index}"
                root.mkdir()
                (root / "Toolkit.exe").write_bytes(b"outer")
                data = root / name
                data.parent.mkdir(parents=True, exist_ok=True)
                data.write_bytes(b"user data")
                with self.assertRaises(self.package.UpdateError):
                    self.package.write_package_manifest(root, "1.6.0", "Toolkit.exe")
                self.assertEqual(data.read_bytes(), b"user data")
                self.assertFalse((root / "update-manifest.json").exists())

    def test_manifest_requires_both_existing_executable_entrypoints(self):
        root = self.package_tree({"Toolkit.exe": b"outer", "library.dll": b"lib"})
        for outer, runtime in (("missing.exe", None), ("library.dll", None),
                               ("Toolkit.exe", "missing.exe"), ("Toolkit.exe", "library.dll")):
            with self.subTest(outer=outer, runtime=runtime), self.assertRaises(self.package.UpdateError):
                self.package.write_package_manifest(root, "1.6.0", outer, runtime)

    def test_load_rejects_corrupted_disk_files_and_malformed_metadata(self):
        root = self.package_tree()
        good = fixture_manifest()
        path = root / "update-manifest.json"
        for mutate in (lambda m: m.update(schema=2), lambda m: m.update(schema=True),
                       lambda m: m.update(extra="no"), lambda m: m.update(version="bad"),
                       lambda m: m.update(build_id="0" * 64),
                       lambda m: m["files"].update({"Toolkit.exe": "zz" * 32}),
                       lambda m: m["files"].update({"../data": "0" * 64}),
                       lambda m: m["files"].update({"toolkit.EXE": "0" * 64}),
                       lambda m: m["files"].update({"runtime/A/x": "0" * 64,
                                                 "runtime/a/y": "0" * 64})):
            metadata = json.loads(json.dumps(good))
            mutate(metadata)
            path.write_text(json.dumps(metadata), encoding="utf-8")
            with self.assertRaises(self.package.UpdateError):
                self.package.load_manifest(root)
        path.write_text(json.dumps(good), encoding="utf-8")
        (root / "Toolkit.exe").write_bytes(b"corrupt")
        with self.assertRaises(self.package.UpdateError):
            self.package.load_manifest(root)

    def test_flat_and_common_directory_archives_extract_verified_utf8_contents(self):
        files = {"Toolkit.exe": b"outer", "runtime/说明.json": "内容".encode("utf-8")}
        for prefix in ("", "CS2Toolkit_v1.6.0/"):
            with self.subTest(prefix=prefix):
                archive = self.archive(files, prefix=prefix)
                root, manifest = self.package.extract_verified_archive(
                    archive, self.root / ("flat" if not prefix else "nested"), "1.6.0",
                    hashlib.sha256(archive.read_bytes()).hexdigest())
                self.assertEqual((root / "runtime/说明.json").read_bytes(), "内容".encode())
                self.assertEqual(set(manifest["files"]), set(files))
                self.assertEqual(root.name, "CS2Toolkit_v1.6.0" if prefix else "flat")

    def test_archive_checksum_is_checked_before_destination_is_created(self):
        archive = self.archive()
        with self.assertRaises(self.package.UpdateError):
            self.extract(archive, expected_sha256="0" * 64)
        self.assertFalse((self.root / "extracted").exists())

    def test_archive_rejects_corrupt_file_missing_extra_and_wrong_version(self):
        variants = [({"Toolkit.exe": b"corrupt"}, fixture_manifest(), ()),
                    ({}, fixture_manifest(), ()),
                    (None, None, (("extra.dll", b"extra"),)),
                    (None, fixture_manifest(version="1.5.9"), ())]
        for files, manifest, extras in variants:
            with self.subTest(files=files, manifest=manifest, extras=extras):
                archive = self.archive(files, manifest, extras=extras)
                with self.assertRaises(self.package.UpdateError):
                    self.extract(archive)
                self.assertFalse((self.root / "extracted/update-manifest.json").exists())

    def test_archive_rejects_paths_duplicates_case_collisions_and_symlinks(self):
        for name in ("../outside", "/absolute", "a\\b", "file:ads", "CON.txt", "bad. ",
                     "toolkit.EXE", "Toolkit.exe", "runtime/A/x.dll", "update-manifest.json"):
            with self.subTest(name=name):
                extras = [(name, b"bad")]
                if name == "runtime/A/x.dll":
                    extras.append(("runtime/a/y.dll", b"bad"))
                archive = self.archive(extras=extras)
                with self.assertRaises(self.package.UpdateError):
                    self.extract(archive)
        archive = self.archive()
        with zipfile.ZipFile(archive, "a") as out:
            link = zipfile.ZipInfo("linked.dll")
            link.create_system = 3
            link.external_attr = (stat.S_IFLNK | 0o777) << 16
            out.writestr(link, "../outside")
        with self.assertRaises(self.package.UpdateError):
            self.extract(archive)
        self.assertFalse((self.root / "outside").exists())

    def test_archive_requires_one_manifest_in_root_or_common_top_level(self):
        variants = [("", False, ()),
                    ("package/nested/", None, ()),
                    ("package/", None, (("outside.dll", b"bad"),)),
                    ("package/", None, (("other/update-manifest.json", b"{}"),))]
        for prefix, manifest, extras in variants:
            with self.subTest(prefix=prefix, manifest=manifest, extras=extras):
                archive = self.archive(manifest=manifest, prefix=prefix, extras=extras)
                with self.assertRaises(self.package.UpdateError):
                    self.extract(archive)

    def test_archive_refuses_nonempty_destination_without_touching_user_data(self):
        destination = self.root / "extracted"
        destination.mkdir()
        (destination / "preconfig.json").write_bytes(b"preserve me")
        with self.assertRaises(self.package.UpdateError):
            self.extract(self.archive())
        self.assertEqual((destination / "preconfig.json").read_bytes(), b"preserve me")
        self.assertEqual(list(destination.iterdir()), [destination / "preconfig.json"])

    def test_extraction_limits_prevent_large_payload_and_keep_ready_marker_absent(self):
        archive = self.archive({'Toolkit.exe': b'x'*32})
        with patch.object(self.package, 'MAX_FILE_BYTES', 16):
            with self.assertRaises(self.package.UpdateError):
                self.extract(archive)
        self.assertFalse((self.root/'extracted/update-manifest.json').exists())

    def test_installed_validation_maps_renamed_outer_entry_and_preserves_user_data(self):
        files = {"Toolkit.exe": b"outer", "runtime/Toolkit.exe": b"runtime"}
        manifest = fixture_manifest(files, runtime_entrypoint="runtime/Toolkit.exe")
        root = self.package_tree(files)
        (root / "Toolkit.exe").rename(root / "我的入口.exe")
        (root / "preconfig.json").write_bytes(b"personal settings")
        self.assertTrue(self.package.validate_installed(root, manifest, "我的入口.exe"))
        self.assertFalse(self.package.validate_installed(root, manifest))
        (root / "runtime/Toolkit.exe").write_bytes(b"tampered")
        self.assertFalse(self.package.validate_installed(root, manifest, "我的入口.exe"))
        self.assertEqual((root / "preconfig.json").read_bytes(), b"personal settings")
        self.assertFalse(self.package.validate_installed(root, manifest, "../other.exe"))

    def test_installed_validation_maps_pyinstaller_entry(self):
        root = self.package_tree({"Renamed.exe": b"outer"})
        self.assertTrue(self.package.validate_installed(root, fixture_manifest(), "Renamed.exe"))

    def test_atomic_json_hashing_and_release_descriptor(self):
        archive = self.root / "发布.zip"
        archive.write_bytes(b"abc")
        digest = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        self.assertEqual(self.package.file_sha256(archive), digest)
        target = self.root / "状态.json"
        target.write_text("old", encoding="utf-8")
        self.package.atomic_json(target, {"message": "完成"})
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"message": "完成"})
        manifest = fixture_manifest()
        descriptor = self.package.write_release_descriptor(archive, manifest)
        self.assertEqual(descriptor, self.root / "发布.update.json")
        self.assertEqual(json.loads(descriptor.read_text(encoding="utf-8")),
                         {"schema": 1, "version": "1.6.0", "archive": "发布.zip",
                          "sha256": digest, "build_id": manifest["build_id"]})
        self.assertEqual((self.root / "发布.zip.sha256").read_text(encoding="utf-8"),
                         digest + "  发布.zip\n")


if __name__ == "__main__":
    unittest.main()
