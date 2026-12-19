FROM python:3.12-slim
ARG APT_MIRROR=deb.debian.org
ARG PIP_INDEX_URL=https://pypi.org/simple
RUN sed -i "s|deb.debian.org|$APT_MIRROR|g" /etc/apt/sources.list.d/debian.sources \
 && apt-get update && apt-get install -y --no-install-recommends chromium fonts-noto-cjk \
 && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir -i "$PIP_INDEX_URL" fastapi==0.115.12 uvicorn==0.34.2 playwright==1.56.0 pypdf==6.12.2 \
 && useradd --uid 10001 --create-home reader
WORKDIR /srv
COPY oa/reader.py oa/check.py ./
ENV TMPDIR=/run/oa HOME=/run/oa PYTHONDONTWRITEBYTECODE=1
USER reader
CMD ["uvicorn","reader:app","--host","0.0.0.0","--port","8091","--no-access-log"]
