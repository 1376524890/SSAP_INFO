FROM node:22-alpine AS client
WORKDIR /build
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ .
RUN npm run typecheck && npm run build

FROM python:3.12-slim
# Debian package mirror for the OCR packages. The default is deb.debian.org; where it is slow or
# unreachable, pass a mirror through APT_MIRROR (compose.yaml forwards the variable from .env).
# LibreOffice (without a GUI) is the fallback reader for legacy .doc/.xls files that antiword and
# xlrd cannot parse — WPS and newer Word writers produce them (2026-12-22, the OA announcements).
ARG APT_MIRROR=deb.debian.org
RUN sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/debian.sources \
    && apt-get update && apt-get install -y --no-install-recommends libarchive-tools antiword tesseract-ocr tesseract-ocr-eng tesseract-ocr-chi-sim libreoffice-writer-nogui libreoffice-calc-nogui \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt ./
# Package index for the Python dependencies. The default is PyPI; where PyPI is slow or unreachable,
# pass a mirror through PIP_INDEX_URL (compose.yaml forwards the variable of the same name from .env).
ARG PIP_INDEX_URL=https://pypi.org/simple
RUN pip install --no-cache-dir -i "${PIP_INDEX_URL}" -r requirements.txt
COPY migrations migrations
COPY demo.py identity.py campus_*.py campus.sql ./
COPY scripts/knowledge_seed.py scripts/register_fixtures.py scripts/dify_deploy.py scripts/start_services.py scripts/
COPY scripts/auto_approve_reviews.py scripts/decide_pending_reviews.py scripts/recategorize_materials.py \
     scripts/review_validity.py scripts/
COPY dify/knowledge/fixtures dify/knowledge/fixtures
COPY dify/apps dify/apps
COPY dify/skills dify/skills
COPY dify/deploy dify/deploy
COPY dify/reports/ingest_runtime.py dify/reports/ingest_runtime.py
COPY --from=client /build/dist static
CMD ["uvicorn","demo:app","--host","0.0.0.0","--port","8080"]
