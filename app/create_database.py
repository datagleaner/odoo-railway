import os
import runpy
import shutil
import sys


def main():
    sys.argv = [
        "odoo",
        "db",
        "init",
        "--force",
        f"--username={os.environ.pop('SETUP_LOGIN')}",
        f"--password={os.environ.pop('SETUP_PASSWORD')}",
    ]
    country = os.environ.pop("SETUP_COUNTRY", "")
    if country:
        sys.argv.append(f"--country={country}")
    sys.argv.append(os.environ.pop("SETUP_DATABASE"))
    runpy.run_path(shutil.which("odoo"), run_name="__main__")


if __name__ == "__main__":
    main()
