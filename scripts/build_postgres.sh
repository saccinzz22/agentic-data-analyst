#!/bin/sh
# Run from the project root. Only installs into .local/pg.
set -eu
root="$PWD"
version=16.16
archive="postgresql-$version.tar.bz2"
mkdir -p .local/build
cd .local/build
if [ ! -f "$archive" ]; then
  curl --fail --show-error --location --proto '=https' "https://ftp.postgresql.org/pub/source/v$version/$archive" -o "$archive"
fi
echo "9d5cd8633043b75740d5d59749c6b7365e6aeb53c47098b1a5e80bb18f87881a  $archive" | shasum -a 256 -c -
tar -xjf "$archive"
cd "postgresql-$version"
./configure --prefix="$root/.local/pg" --without-icu --without-readline
make -s -j 5
make -s install
"$root/.local/pg/bin/postgres" --version
