FROM python:3.12-slim

RUN pip install --no-cache-dir "nativ>=0.6.0,<0.7" PyYAML polib && \
    apt-get update && apt-get install -y --no-install-recommends git && \
    rm -rf /var/lib/apt/lists/*

COPY localize.py entrypoint.sh /
RUN chmod +x /entrypoint.sh

ENTRYPOINT ["/entrypoint.sh"]
