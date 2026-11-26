FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    QUOTEDESK_HOME=/app QUOTEDESK_DEMO=1 QUOTEDESK_PACE_MS=250 TZ=Europe/Rome PORT=8162 FORWARDED_ALLOW_IPS=127.0.0.1
WORKDIR /app
COPY requirements.lock pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir -c requirements.lock . && useradd -u 10001 -m desk
COPY data ./data
COPY evals/results ./evals/results
COPY evals/blind-1/first_run ./evals/blind-1/first_run
COPY evals/blind-2/first_run ./evals/blind-2/first_run
COPY docs/simulation.json ./docs/
USER 10001
EXPOSE 8162
HEALTHCHECK --interval=30s --timeout=3s --start-period=40s CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8162/health').status==200 else 1)"
CMD ["sh", "-c", "python -m quotedesk.web --host 0.0.0.0 --port ${PORT}"]
