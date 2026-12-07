FROM node:22-alpine AS client
WORKDIR /build
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ .
RUN npm run typecheck && npm run build

FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY demo.py identity.py campus_*.py campus.sql ./
COPY scripts/knowledge_seed.py scripts/
# CI pipes tests/python/*.py into the container over stdin; the Service API fixtures they read must be present.
COPY tests/fixtures tests/fixtures
COPY --from=client /build/dist static
CMD ["uvicorn","demo:app","--host","0.0.0.0","--port","8080"]
