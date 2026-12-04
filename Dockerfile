FROM node:22-alpine AS client
WORKDIR /build
COPY web/package.json ./
RUN npm install --no-audit --no-fund
COPY web/ .
RUN npm run build

FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir fastapi==0.115.12 uvicorn==0.34.2 'psycopg[binary]==3.2.9'
COPY demo.py identity.py ./
COPY docs/development.md docs/development.md
COPY --from=client /build/dist static
CMD ["uvicorn","demo:app","--host","0.0.0.0","--port","8080"]
