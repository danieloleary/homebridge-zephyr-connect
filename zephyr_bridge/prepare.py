"""Prepare the plugin's private Python environment after a UI setup request."""

import argparse
import hashlib
import os
import subprocess
import sys
import venv
from pathlib import Path

from .private_files import Refused, atomic_json, check_private, runtime_lock

LOCK = Path(__file__).with_name("requirements.lock")


def prepare(runtime: Path) -> None:
    if not (3, 12) <= sys.version_info[:2] < (3, 15):
        raise Refused("Python 3.12 through 3.14 is required.", "python_required")
    with runtime_lock(runtime, name="setup.lock"), runtime_lock(runtime, wait=25):
        marker = runtime / "prepared.json"
        marker.unlink(missing_ok=True)
        target = runtime / "venv"
        if target.exists() or target.is_symlink():
            check_private(target, kind="directory")
        try:
            venv.EnvBuilder(with_pip=True, symlinks=True, clear=True).create(target)
        except (OSError, subprocess.SubprocessError):
            raise Refused(
                "Python could not prepare its private environment.", "python_required"
            ) from None
        # EnvBuilder may make the directory with a broader default mode on
        # some Python installations; all setup runs with umask 077.
        check_private(target, kind="directory")
        python = target / "bin" / "python"
        env = {**os.environ, "PIP_CONFIG_FILE": os.devnull}
        for args, timeout in (
            (
                [
                    "-m",
                    "pip",
                    "--isolated",
                    "--disable-pip-version-check",
                    "install",
                    "--no-input",
                    "--index-url",
                    "https://pypi.org/simple",
                    "--require-hashes",
                    "--only-binary=:all:",
                    "--requirement",
                    str(LOCK),
                ],
                240,
            ),
            (["-m", "pip", "--isolated", "check"], 30),
            (
                [
                    "-B",
                    "-c",
                    "import aiohttp, pyzephyrconnect, pydantic; import zephyr_bridge.worker",
                ],
                15,
            ),
        ):
            subprocess.run(
                [str(python), "-E", "-s", *args],
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
                check=True,
            )
        atomic_json(marker, {"requirements_sha256": hashlib.sha256(LOCK.read_bytes()).hexdigest()})


def main() -> int:
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("--runtime", type=Path, required=True)
    args = parser.parse_args()
    try:
        prepare(args.runtime)
    except Refused as error:
        print(error.code, flush=True)
        return 1
    except Exception:
        print("prepare_failed", flush=True)
        return 1
    print("prepared", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
