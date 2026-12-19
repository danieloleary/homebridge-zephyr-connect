"""Assert that both distribution packages contain their public entry points and assets."""

import sys
import tarfile
import zipfile
from pathlib import Path


def check_members(names: list[str], required: set[str]) -> None:
    missing = required - set(names)
    if missing:
        raise SystemExit(f"Missing package files: {sorted(missing)}")
    excluded = {
        "session.json",
        "pending.json",
        "state.json",
        "owner.lock",
        ".venv",
        "node_modules",
        ".env",
    }
    if any(
        excluded.intersection(Path(name).parts) or name.endswith((".sock", ".pem", ".key"))
        for name in names
    ):
        raise SystemExit("Private runtime or development artifacts in distribution")


def main(directory: Path) -> None:
    (npm,) = directory.glob("homebridge-zephyr-connect-*.tgz")
    with tarfile.open(npm) as archive:
        check_members(
            archive.getnames(),
            {
                "package/dist/index.js",
                "package/dist/platform.js",
                "package/config.schema.json",
                "package/LICENSE",
                "package/README.md",
                "package/docs/commissioning.md",
            },
        )
    (wheel,) = directory.glob("olearygood_zephyr_bridge-*.whl")
    with zipfile.ZipFile(wheel) as archive:
        check_members(
            archive.namelist(),
            {
                "zephyr_bridge/cli.py",
                "zephyr_bridge/mcp_server.py",
                "zephyr_bridge/worker.py",
                "zephyr_bridge/web/index.html",
                "zephyr_bridge/web/panel.js",
                "zephyr_bridge/web/style.css",
                "zephyr_bridge/web/icon.png",
            },
        )
    print("Distribution contents passed")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
