"""Build the M2 processor Lambda zip reproducibly and print its content-addressed S3 key.

The zip holds only the modules the Lambda imports. Fixed timestamps and order make
the bytes depend on the code alone, so the key changes exactly when the code does,
and CloudFormation updates the function only then.
"""

import argparse
import hashlib
import json
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULES = ("__init__.py", "dynamo_writer.py", "handler.py", "validator.py")
KEY_PREFIX = "mbta/processor/dev/processor-"


def build(output):
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in MODULES:
            info = zipfile.ZipInfo(f"processor/{name}", date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, (ROOT / "processor" / name).read_bytes())
    digest = hashlib.sha256(Path(output).read_bytes()).hexdigest()
    return {
        "zip": str(output),
        "sha256": digest,
        "key": f"{KEY_PREFIX}{digest[:16]}.zip",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, help="path of the zip to write")
    print(json.dumps(build(parser.parse_args().output)))


if __name__ == "__main__":
    main()
