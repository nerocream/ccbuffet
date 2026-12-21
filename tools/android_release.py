"""Sign a verified arm64 APK; publish only after it passes the same audit again."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import tempfile
from pathlib import Path

from tools.android_check import (
    ANDROID,
    CERT,
    PACKAGE,
    ROOT,
    digest,
    inspect,
    run,
    signer,
)

UNSIGNED = ANDROID / "app/build/outputs/apk/release/app-release-unsigned.apk"
CANDIDATE = ROOT / ".tools/android/release/ccbuffet.apk"
DEST = ROOT / "安卓版"
SIGNING = ROOT / ".android-signing"
KEY = SIGNING / "ccbuffet.p12"
PASS = SIGNING / "passphrase.dpapi"
BINDING = "ccbuffet-signing-v1|" + PACKAGE


def safe_folder(folder):
    if folder.resolve() != folder or not folder.is_relative_to(ROOT):
        raise ValueError("Unexpected release directory")
    folder.mkdir(parents=True, exist_ok=True)


def credentials():
    # Import service settings only for signing. Standard builds use the stdlib.
    from ink import config

    safe_folder(SIGNING)
    for file in (KEY, PASS, CERT):
        if file.is_symlink() or file.resolve() != file:
            raise ValueError("Refusing a linked signing artifact")
    if not KEY.is_file() or not PASS.is_file():
        if any(p.exists() for p in (CERT, KEY, PASS, DEST / "ccbuffet.apk", CANDIDATE)):
            raise RuntimeError(
                "Restore the existing private key and DPAPI credential before signing an update"
            )
        # Only the subprocess running keytool or apksigner receives this secret.
        password = secrets.token_urlsafe(48)
        wrapped = config.seal(password, BINDING)
        if config.unlock(wrapped, BINDING) != password:
            raise RuntimeError("The current Windows account cannot persist the signing credential")
        with tempfile.TemporaryDirectory(dir=SIGNING) as tmp:
            staged = Path(tmp) / "ccbuffet.p12"
            run(
                Path(os.environ["JAVA_HOME"]) / "bin/keytool.exe",
                "-genkeypair",
                "-noprompt",
                "-keystore",
                staged,
                "-storetype",
                "PKCS12",
                "-storepass:env",
                "CCBUFFET_SIGN_PASS",
                "-keypass:env",
                "CCBUFFET_SIGN_PASS",
                "-alias",
                "ccbuffet",
                "-keyalg",
                "RSA",
                "-keysize",
                3072,
                "-sigalg",
                "SHA256withRSA",
                "-validity",
                12500,
                "-dname",
                "CN=ccbuffet Park Android",
                env={**os.environ, "CCBUFFET_SIGN_PASS": password},
            )
            with PASS.open("x", encoding="ascii") as f:
                f.write(wrapped)
            staged.rename(KEY)
    return {**os.environ, "CCBUFFET_SIGN_PASS": config.unlock(PASS.read_text("ascii").strip(), BINDING)}


def save_meta(directory, report):
    for name, body in (
        ("version.json", json.dumps(report, ensure_ascii=False, indent=2) + "\n"),
        ("SHA256SUMS.txt", f"{report['sha256']}  ccbuffet.apk\n"),
    ):
        with tempfile.NamedTemporaryFile("w", encoding="utf8", dir=directory, delete=False) as tmp:
            tmp.write(body)
        os.replace(tmp.name, directory / name)


def sign():
    inspect(UNSIGNED, signed=False)
    safe_folder(CANDIDATE.parent)
    with tempfile.TemporaryDirectory(dir=CANDIDATE.parent) as tmp:
        target = Path(tmp) / "ccbuffet.apk"
        signer(
            "sign",
            "--ks",
            KEY.relative_to(ROOT),
            "--ks-key-alias",
            "ccbuffet",
            "--ks-pass",
            "env:CCBUFFET_SIGN_PASS",
            "--key-pass",
            "env:CCBUFFET_SIGN_PASS",
            "--v2-signing-enabled",
            "true",
            "--v3-signing-enabled",
            "true",
            "--v4-signing-enabled",
            "false",
            "--out",
            target.relative_to(ROOT),
            UNSIGNED.relative_to(ROOT),
            env=credentials(),
        )
        report = inspect(target)
        if not CERT.exists():
            with CERT.open("x", encoding="ascii") as f:
                f.write(report["signerSha256"] + "\n")
        target.replace(CANDIDATE)
    save_meta(CANDIDATE.parent, report)
    print("Verified signed candidate", CANDIDATE.relative_to(ROOT))
    return report


def deploy():
    safe_folder(DEST)
    final = DEST / "ccbuffet.apk"
    if final.resolve() != final or final.is_symlink():
        raise RuntimeError("Refusing a linked Android destination")
    if not CERT.is_file():
        raise RuntimeError("Missing pinned certificate")
    report = inspect(CANDIDATE)
    if final.exists():
        previous = DEST / "version.json"
        if not previous.exists():
            raise RuntimeError("Existing APK lacks its build record")
        old = json.loads(previous.read_text("utf8"))
        if old["sha256"] != digest(final):
            raise RuntimeError("Unexpected prior APK. Preserve it before installing this release.")
        if old["sha256"] != report["sha256"] and report["versionCode"] <= old["versionCode"]:
            raise RuntimeError("Use a higher ccBuild for a new APK with the same version")
    with tempfile.TemporaryDirectory(dir=DEST) as tmp:
        copy = Path(tmp) / "ccbuffet.apk"
        shutil.copyfile(CANDIDATE, copy)
        if digest(copy) != report["sha256"]:
            raise RuntimeError("Staged APK hash mismatch")
        guide = Path(tmp) / "使用说明.txt"
        shutil.copyfile(ANDROID / guide.name, guide)
        copy.replace(final)
        guide.replace(DEST / guide.name)
    save_meta(DEST, report)
    print("Installed verified local APK", final)
    return report


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--stage-only", action="store_true")
    group.add_argument("--deploy-staged", action="store_true")
    args = parser.parse_args()
    report = None
    if not args.deploy_staged:
        report = sign()
    if not args.stage_only:
        report = deploy()
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
