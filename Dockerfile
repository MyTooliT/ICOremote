# ICOremote service: upload, update and download of recordings to S3 storage
FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    ICOREMOTE_HOST=0.0.0.0 \
    ICOREMOTE_DATA_DIR=/data \
    ICOREMOTE_FILES_DIR=/files

WORKDIR /app
COPY pyproject.toml README.md ./
COPY icoremote ./icoremote
RUN pip install --no-cache-dir ".[service]" \
    && useradd --system --uid 10001 icoremote \
    && mkdir /data /files && chown icoremote /data /files

USER icoremote
VOLUME ["/data", "/files"]
EXPOSE 33240
HEALTHCHECK --interval=30s --timeout=3s \
    CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:33240/api/v1/health')"
CMD ["icoremote-service"]
