"""Check the published members, reviewed fixture images, and private-data patterns."""

import hashlib
import json
import re
import sys
import tarfile
import zipfile
from pathlib import Path

PYTHON_FILES = {
    f"zephyr_bridge/{name}"
    for name in (
        "__init__.py",
        "__main__.py",
        "cli.py",
        "dashboard.py",
        "mcp_server.py",
        "models.py",
        "prepare.py",
        "private_files.py",
        "protocol.py",
        "requirements.lock",
        "runtime.py",
        "service.py",
        "setup.py",
        "vendor.py",
        "worker.py",
        "web/icon.png",
        "web/index.html",
        "web/panel.js",
        "web/style.css",
    )
}
SETTINGS_SCREENSHOTS = {
    "settings-sign-in.png",
    "settings-confirm.png",
    "settings-connected.png",
    "settings-rejected.png",
}
NPM_FILES = (
    PYTHON_FILES
    | {
        f"dist/{module}.{ext}"
        for module in ("index", "levels", "managed", "platform", "protocol")
        for ext in ("d.ts", "js", "js.map")
    }
    | {
        f"docs/screenshots/{name}"
        for name in SETTINGS_SCREENSHOTS
        | {
            "desktop.png",
            "mobile.png",
            "unavailable-mobile.png",
            "uncertain.png",
            "settings-provenance.json",
        }
    }
    | {
        "CHANGELOG.md",
        "LICENSE",
        "README.md",
        "config.schema.json",
        "package.json",
        "docs/api.md",
        "docs/commissioning.md",
        "docs/icon.png",
        "examples/claude-mcp.json",
        "examples/homebridge-platform.json",
        "homebridge-ui/prepare.js",
        "homebridge-ui/server.js",
        "homebridge-ui/setup-jobs.js",
        "homebridge-ui/public/icon.png",
        "homebridge-ui/public/index.html",
        "homebridge-ui/public/style.css",
        "homebridge-ui/public/ui.js",
    }
)
PRIVATE_PATTERNS = (
    rb"-----BEGIN (?:RSA |EC |OPENSSH |ENCRYPTED )?PRIVATE KEY-----",
    rb"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b",
    rb"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b",
    rb"\bBearer\s+[A-Za-z0-9_./+=-]{20,}",
    rb'"(?:password|id_token|refresh_token|access_token|client_secret|secret_access_key)"\s*:\s*"[^"\n]+"',
    rb"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b",
    rb"\b(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}\b",
    rb"/(?:Users|Volumes)/[^/\s]+/",
)


def check_members(files: dict[str, bytes], expected: set[str]) -> None:
    if set(files) != expected:
        # Never print unknown paths, which may themselves contain private data.
        raise SystemExit(
            f"Distribution inventory differs (missing {len(expected - set(files))}, unexpected {len(set(files) - expected)})"
        )
    for name, body in files.items():
        if name.endswith(".png"):
            continue
        if any(re.search(pattern, body, re.IGNORECASE) for pattern in PRIVATE_PATTERNS):
            raise SystemExit(f"Private-data pattern in allowlisted distribution member {name}")


def tar_files(path: Path) -> dict[str, bytes]:
    result = {}
    with tarfile.open(path) as archive:
        for member in archive.getmembers():
            if member.isdir():
                continue
            name = member.name.split("/", 1)[-1]
            if not member.isfile() or name in result:
                raise SystemExit("Invalid or duplicate distribution member")
            handle = archive.extractfile(member)
            assert handle is not None
            with handle:
                result[name] = handle.read()
    return result


def check_screenshots(files: dict[str, bytes]) -> None:
    manifest = json.loads(files["docs/screenshots/settings-provenance.json"])
    if (
        manifest.get("source") != "ui-test/settings.spec.ts"
        or set(manifest["screenshots"]) != SETTINGS_SCREENSHOTS
    ):
        raise SystemExit("Settings screenshot provenance is incomplete")
    for name, entry in manifest["screenshots"].items():
        if hashlib.sha256(files[f"docs/screenshots/{name}"]).hexdigest() != entry["sha256"]:
            raise SystemExit("Settings screenshot provenance hash mismatch")


def main(directory: Path) -> None:
    (npm,) = directory.glob("homebridge-zephyr-connect-*.tgz")
    files = tar_files(npm)
    check_members(files, NPM_FILES)
    check_screenshots(files)
    (wheel,) = directory.glob("olearygood_zephyr_bridge-*.whl")
    with zipfile.ZipFile(wheel) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    metadata = wheel.name.removesuffix("-py3-none-any.whl") + ".dist-info"
    expected = PYTHON_FILES | {
        f"{metadata}/{name}"
        for name in ("METADATA", "WHEEL", "entry_points.txt", "licenses/LICENSE", "RECORD")
    }
    check_members(files, expected)
    (sdist,) = directory.glob("olearygood_zephyr_bridge-*.tar.gz")
    check_members(
        tar_files(sdist),
        PYTHON_FILES | {".gitignore", "LICENSE", "README.md", "pyproject.toml", "PKG-INFO"},
    )
    print("Exact distribution contents, privacy patterns and screenshot provenance passed")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
