# Olist source and local copies

The [Brazilian E-Commerce Public Dataset by Olist](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce) was downloaded on 14 December 2026 via Kaggle's public dataset download endpoint. Review the terms on Kaggle before redistribution. This repository excludes the archive, raw CSVs and the database from Git.

From the repository root, run `uv run python scripts/download_data.py`. The script verifies the archive against SHA-256 `967e41e04fc306fe604e2a693f488995a8b41e5047418f8a5c8e4abd6deca784`, reads only eight known filenames, and refuses to overwrite different CSVs. The original archive in `data/raw/` also contains geolocation. That file is neither extracted nor imported.

If Kaggle asks for authentication, sign in at the source link, accept any required terms, and download the ZIP manually. Use `uv run python scripts/download_data.py --zip "/path/to/download.zip"`. An authenticated official Kaggle CLI can also retrieve the ZIP with `kaggle datasets download -d olistbr/brazilian-ecommerce -p data/raw`. Pass the resulting ZIP to the same verification command. Keep Kaggle credentials outside this project.

A changed hash could mean a new release, repackaging or a non-ZIP response. Check the source, inspect the archive and revalidate the schema and reference answers before intentionally adopting a different snapshot. Never replace the hash just to silence the check.

`scripts/ingest_data.py` loads the raw data into the private PostgreSQL cluster in `.local/pgdata`. The file `data/processed/quality.json` records the input hashes, missing values, duplicate key counts and coverage. `python -m evaluation.verify_references` writes `data/processed/references.json`. Reviewed aggregate snapshots are kept in [reports/evaluation](../reports/evaluation). See the [data dictionary](../docs/data_dictionary.md) for grains and missingness.
