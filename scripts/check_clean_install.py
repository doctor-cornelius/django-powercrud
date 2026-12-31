"""Run the installed-wheel CRUD smoke test in four fresh environments."""

import shutil
import subprocess
import sys
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory


def check_wheel(wheel: Path) -> int:
    """Run every Django and pack combination and report failures together."""
    checkout = Path(__file__).resolve().parents[1]
    failures = []
    for version, pack in product(("5.2", "6.1"), ("daisyui", "bootstrap5")):
        label = f"Django {version} / {pack}"
        print(f"=== {label} ===", flush=True)
        with TemporaryDirectory(prefix="powercrud-clean-install-") as temporary:
            directory = Path(temporary)
            environment = directory / "venv"
            interpreter = environment / "bin/python"
            probe = directory / "smoke_installed_crud.py"
            shutil.copyfile(checkout / "scripts/smoke_installed_crud.py", probe)
            commands = [
                ["uv", "venv", "--python", sys.executable, str(environment)],
                [
                    "uv", "pip", "install", "--python", str(interpreter), "--constraint",
                    str(checkout / f"requirements/constraints-django{version.replace('.', '')}.txt"),
                    str(wheel),
                ],
                [str(interpreter), "-I", str(probe), pack, str(checkout)],
            ]
            try:
                for command in commands:
                    subprocess.run(command, cwd=directory, check=True)
            except subprocess.CalledProcessError:
                print(f"FAIL {label}", flush=True)
                failures.append(label)
    if failures:
        print("Failed combinations: " + ", ".join(failures), flush=True)
    return bool(failures)


if __name__ == "__main__":
    sys.exit(check_wheel(Path(sys.argv[1]).resolve(strict=True)))
