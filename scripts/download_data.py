"""Fetch the public archive, or import a manually downloaded ZIP without overwriting CSVs."""

import argparse
import hashlib
import shutil
import urllib.request
from pathlib import Path
from zipfile import ZipFile

from analyst.config import RAW
from analyst.database.schema import TABLES, filename

URL = "https://api.kaggle.com/v1/datasets/download/olistbr/brazilian-ecommerce"
SHA = "967e41e04fc306fe604e2a693f488995a8b41e5047418f8a5c8e4abd6deca784"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zip", type=Path, default=RAW / "olist-kaggle.zip")
    archive = parser.parse_args().zip
    RAW.mkdir(parents=True, exist_ok=True)
    if not archive.exists() and archive == RAW / "olist-kaggle.zip":
        with urllib.request.urlopen(URL, timeout=180) as response:
            blob = response.read()
        if hashlib.sha256(blob).hexdigest() != SHA:
            raise SystemExit("Unexpected Kaggle response or version. See data/README.md.")
        with archive.open("xb") as dest:
            dest.write(blob)
    with archive.open("rb") as src:
        if hashlib.file_digest(src, "sha256").hexdigest() != SHA:
            raise SystemExit(
                "Archive differs from the pinned release. Check its origin and version."
            )
    with ZipFile(archive) as source:
        for name in TABLES:
            target = RAW / filename(name)
            with source.open(target.name) as stream:
                if target.exists():
                    if target.read_bytes() != stream.read():
                        raise SystemExit(f"Existing file differs: {target.name}")
                else:
                    with target.open("xb") as dest:
                        shutil.copyfileobj(stream, dest)
    print(f"Verified {len(TABLES)} raw CSVs and archive SHA-256 {SHA}")


if __name__ == "__main__":
    main()
