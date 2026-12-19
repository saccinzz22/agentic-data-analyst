set -eu
python -m pip install -r requirements-demo.txt

cd web
npm ci --no-audit --no-fund
npm run build
