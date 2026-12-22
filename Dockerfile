FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOST=0.0.0.0 PORT=8000 DATA_DIR=/app/storage
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 ca-certificates && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN --mount=type=cache,target=/root/.cache/pip pip install --retries 6 --timeout 60 -r requirements.txt
COPY scripts/download.py scripts/check_disk.py scripts/container.py scripts/
RUN python scripts/download.py
COPY app app
COPY web web
COPY run.py .
RUN mkdir -p /app/storage && chown 10001:10001 /app/storage
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=6s --start-period=40s --retries=3 CMD python -c "import urllib.request, os; urllib.request.urlopen('http://127.0.0.1:'+os.environ['PORT']+'/healthz',timeout=4)"
CMD ["python","scripts/container.py"]
