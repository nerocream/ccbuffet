"""Public smoke tests. No Android SDK, personal data, model files or network."""
import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from tools import android_core, park_assets, prepare_android as kit


class RepositoryTests(unittest.TestCase):
    def test_shared_modules_resolve(self):
        self.assertEqual(android_core.validate(), len(android_core.CORE))

    def test_pinned_sources_cover_all_bundled_sites(self):
        names = set(park_assets.upstream_files())
        for site in park_assets.NAMES:
            self.assertIn(f"assets/sources/{site}.js", names)

    def test_locked_inputs(self):
        lock = kit.read_lock()
        self.assertEqual(lock["tag"].split("-")[-1], lock["archive"].split("-")[1])
        paths = kit.targets(kit.ROOT, lock["files"])
        self.assertIn("android/kit/assets/runtime/manifest.json", paths)
        for abi in ("arm64-v8a", "x86_64"):
            self.assertIn(f"park-kit/jniLibs/{abi}/libpark_ffi.so", paths)


class RestoreTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name).resolve()
        self.archive = self.root / "local.zip"
        self.files = {"android/kit/example": b"android", "park-kit/example": b"runtime"}
        self.dest = self.root / ".tools"
        with zipfile.ZipFile(self.archive, "w") as z:
            for key, value in self.files.items():
                z.writestr(".tools/" + key, value)
            z.writestr("README.md", b"old documentation")
            z.writestr(".tools/not-locked", b"unexpected")
        self.lock = {
            "tag": "v0.0.1-101",
            "archive": "ccbuffet-101-source.zip",
            "size": self.archive.stat().st_size,
            "sha256": kit.digest(self.archive),
            "files": {name: hashlib.sha256(data).hexdigest() for name, data in self.files.items()},
        }

    def test_only_restore_dependencies_and_reuse_verified_inputs(self):
        readme = self.root / "README.md"
        readme.write_bytes(b"work in progress")
        self.assertEqual(kit.prepare(self.root, self.lock, self.archive), 2)
        self.assertEqual(readme.read_bytes(), b"work in progress")
        self.assertFalse((self.dest / "not-locked").exists())
        with patch.object(kit, "download", side_effect=AssertionError("unexpected download")):
            self.assertEqual(kit.prepare(self.root, self.lock), 0)
            self.assertEqual(kit.prepare(self.root, self.lock, check=True), 0)

    def test_check_does_not_download_or_create_directories(self):
        with patch.object(kit, "download", side_effect=AssertionError("unexpected download")):
            with self.assertRaisesRegex(ValueError, "Missing"):
                kit.prepare(self.root, self.lock, check=True)
        self.assertFalse(self.dest.exists())

    def test_refuse_corrupt_archive(self):
        self.lock["sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            kit.prepare(self.root, self.lock, self.archive)
        self.assertFalse((self.dest / "android").exists())

    def test_no_partial_install_when_last_file_does_not_match(self):
        self.lock["files"]["park-kit/example"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            kit.prepare(self.root, self.lock, self.archive)
        self.assertFalse((self.dest / "android/kit/example").exists())

    def test_keep_local_changes(self):
        dest = self.dest / "park-kit/example"
        dest.parent.mkdir(parents=True)
        dest.write_bytes(b"custom build")
        with self.assertRaisesRegex(ValueError, "Modified input"):
            kit.prepare(self.root, self.lock, self.archive)
        self.assertEqual(dest.read_bytes(), b"custom build")
        self.assertFalse((self.dest / "android/kit/example").exists())

    def test_unsafe_lock_paths(self):
        for name in ["ink/app.py", "../README.md", "/tmp/out", "android/kit/../../out",
                     "park-kit/a\\b", "native-deps/file:other", "park-kit//file"]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                kit.targets(self.root, {name: "0" * 64})

    def test_reject_unpinned_archive_url(self):
        self.lock["tag"] = "latest"
        path = self.root / "test.json"
        path.write_text(json.dumps(self.lock), encoding="utf-8")
        with self.assertRaises(ValueError):
            kit.read_lock(path)


if __name__ == "__main__":
    unittest.main()
