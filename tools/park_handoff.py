"""Assemble a local handoff from a verified APK and an allowlist of build inputs."""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

from tools.android_check import ROOT, inspect
from tools.android_release import CANDIDATE
from tools.park_assets import NAMES, REV, UP, upstream_files

OUT = ROOT / "交付"
EXCLUDE = {".git", ".gradle", ".kotlin", ".android-signing", "__pycache__", "build", "工作数据"}
UNSAFE = {".env", ".dpapi", ".p12", ".jks", ".keystore", ".pem", ".sqlite", ".sqlite3", ".apk", ".db"}


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def own_sources():
    files = [
        "README.md", "CONTRIBUTING.md", ".gitattributes", "tools/android-kit.lock.json",
        ".gitignore", "AppsScript.gs", "THIRD_PARTY.md", "requirements.txt", "BUILD-PARK.md", "PARK-NOTICE.md", "更新发布.md",
        "android/app/build.gradle", "android/build.gradle", "android/gradle.properties", "android/settings.gradle",
        "android/gradlew", "android/gradlew.bat", "android/使用说明.txt", "android/THIRD_PARTY_ANDROID.md",
        "android/shared-modules.txt", "android/python-wheels.json", "android/release-certificate.sha256",
        ".tools/native-deps/jna-5.18.1.aar",
    ]
    for folder, patterns in {
        "ink": ("*.py", "*.json"),
        "android/app/src": ("**/*.kt", "**/*.java", "**/*.xml", "**/*.png", "**/*.py", "**/*.aidl"),
        "android/gradle/wrapper": ("gradle-wrapper.jar", "gradle-wrapper.properties"),
        "android/native": ("*.cpp", "CMakeLists.txt", "sources.json"),
        "android/pdf": ("*.cpp", "CMakeLists.txt", "sources.json"),
        "tools": ("*.py", "*.ps1", "SignData.java", "park-js/*.json"),
        ".tools/android/kit/assets": ("**/*.txt", "**/*.md", "**/*.gs", "**/*.json", "**/*.ccb"),
        ".tools/android/kit/jni": ("**/*.so",),
        ".tools/android/kit/pdf": ("**/*.so",),
        ".tools/android/kit/wheels": ("*.whl",),
        ".tools/android/kit/python": ("*.whl",),
        ".tools/android/kit/qa": ("test-*.pdf", "test-formats.zip", "test-thread-scale.ort"),
        ".tools/park-kit": ("assets.sha256.json", "assets/**/*.js", "assets/**/*.json", "assets/**/*.txt",
                            "jniLibs/*/libpark_ffi.so", "kotlin/**/*.kt"),
    }.items():
        for pattern in patterns:
            files.extend(p.relative_to(ROOT).as_posix() for p in (ROOT / folder).glob(pattern) if p.is_file())
    return sorted(set(files))


def runtime_source(p):
    return p in {"Cargo.toml", "Cargo.lock", "LICENSE", "README.md", "pubspec.yaml", "tools/build_android_core.py",
                 "assets/public-contract.json", "assets/sources/index.json", "clients/web/scripts/build-polyfills.mjs",
                 "clients/web/packages/domain-model/src/block-vocabulary.json",
                 "clients/android/app/src/main/kotlin/com/hentaipark/hentai_park/Discovery.kt",
                 "clients/android/app/src/main/kotlin/com/hentaipark/hentai_park/DiscoveryFilters.kt",
                 "clients/android/app/src/main/kotlin/com/hentaipark/hentai_park/SiteBrowserHeader.kt",
                 "clients/android/app/src/main/kotlin/com/hentaipark/hentai_park/WorkListPosition.kt",
                 "clients/android/app/src/main/kotlin/com/hentaipark/hentai_park/ChapterReader.kt",
                 "clients/android/app/src/main/kotlin/com/hentaipark/hentai_park/ComicLayouts.kt",
                 "clients/android/app/src/main/kotlin/com/hentaipark/hentai_park/SettingsPage.kt",
                 "clients/android/app/src/main/kotlin/com/hentaipark/hentai_park/MainActivity.kt",
                 "clients/android/app/src/main/kotlin/com/hentaipark/hentai_park/OnlineDetail.kt",
                 "docs/DESIGN.md", "docs/design/ANDROID.md", "docs/SOURCE_API.md"} or (
        p.startswith(("native/", "clients/linux/", "tools/park-bindgen/", "assets/runtime/", "assets/search/", "assets/i18n/"))
    ) or p in {"assets/sources/" + s + ".js" for s in NAMES}


def guarded(path):
    p = ROOT / path
    if (p.resolve(strict=True) != p or not p.is_relative_to(ROOT) or not p.is_file()
            or p.suffix.lower() in UNSAFE or set(PurePosixPath(path).parts).intersection(EXCLUDE)
            or p.name.startswith(".env") or p.name == "local.properties"):
        raise RuntimeError("Unsafe handoff input: " + path)
    return p


def make_source(target, *, public=False):
    from tools.park_native_paths import ABIS, prepare
    for abi in ABIS:
        prepare(abi)
    sources = own_sources()
    if public:
        # Release builds never consume the local emulator app or QA datasets.
        sources = [p for p in sources if not p.startswith((
            "android/app/src/androidTest/", "android/app/src/debug/", ".tools/android/kit/qa/",
            "tools/test_", "tools/park_avd.", "tools/android_avd.",
        ))]
    upstream = {n: digest(UP / n) for n in upstream_files() if runtime_source(n)}
    locales = {"assets/i18n/" + lang + ".json" for lang in ("zh-Hans", "zh-Hant", "ja", "ko", "es", "ru", "ar", "en")}
    if missing := locales - upstream.keys():
        raise RuntimeError("Missing park-domain compile-time locales: " + ", ".join(sorted(missing)))
    sources.extend(".upstream/Hentai-Park/" + name for name in upstream)
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=5) as archive:
        manifest = {"commit": REV, "files": upstream}
        archive.writestr(".upstream/source-manifest.json", json.dumps(manifest, indent=2))
        archive.write(UP / "LICENSE", "LICENSE")
        checks = {}
        for name in sorted(sources):
            path = guarded(name)
            compression = zipfile.ZIP_STORED if path.suffix in {".whl", ".png", ".zip", ".ccb", ".jar", ".aar"} else zipfile.ZIP_DEFLATED
            archive.write(path, name, compress_type=compression)
            checks[name] = digest(path)
        archive.writestr("SOURCE-SHA256.json", json.dumps(checks, ensure_ascii=False, indent=2))
    with zipfile.ZipFile(target) as archive:
        for name, sha in checks.items():
            with archive.open(name) as f:
                if hashlib.file_digest(f, "sha256").hexdigest() != sha:
                    raise RuntimeError("Source archive mismatch: " + name)
        if len(archive.infolist()) != len(set(archive.namelist())):
            raise RuntimeError("Duplicate archive member")
    print(f"Verified {len(checks)} build inputs including {len(upstream)} upstream files")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-only", action="store_true")
    parser.add_argument("--public", action="store_true", help="Omit local QA code, test assets and emulator tools")
    args = parser.parse_args()
    OUT.mkdir(exist_ok=True)
    if OUT.resolve() != OUT:
        raise RuntimeError("Unexpected handoff directory")
    report = None if args.source_only else inspect(CANDIDATE)
    name = "ccbuffet" if not report else "ccbuffet-v{}-r{}".format(report["version"], report["versionCode"] % 100)
    with tempfile.TemporaryDirectory(dir=OUT) as tmp:
        staging = Path(tmp)
        src = staging / (name + "-source.zip")
        make_source(src, public=args.public)
        if report:
            apk = staging / (name + ".apk")
            shutil.copyfile(CANDIDATE, apk)
            if digest(apk) != report["sha256"]:
                raise ValueError("APK delivery copy mismatch")
            report.update(file=apk.name, source=src.name, sourceSha256=digest(src))
            (staging / "version.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", "utf8")
            shutil.copyfile(ROOT / "android/使用说明.txt", staging / "使用说明.txt")
            shutil.copyfile(ROOT / "PARK-NOTICE.md", staging / "组件与许可.md")
            shutil.copyfile(UP / "LICENSE", staging / "LICENSE")
            (staging / "SHA256SUMS.txt").write_text(
                "".join(f"{digest(f)}  {f.name}\n" for f in sorted(staging.iterdir())), "utf8")
        for file in staging.iterdir():
            dest = OUT / file.name
            if dest.is_symlink() or (dest.exists() and file.suffix == ".apk" and digest(dest) != digest(file)):
                raise RuntimeError("Refusing to overwrite a different release with the same filename")
            file.replace(dest)
            print(dest.relative_to(ROOT))


if __name__ == "__main__":
    main()
