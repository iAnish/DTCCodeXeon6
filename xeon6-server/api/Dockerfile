# Fleet Insight API: Starlette + Intel(R) Extension for Scikit-learn (oneDAL)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DATA_DIR=/data \
    KNOWLEDGE_DIR=/app/knowledge

WORKDIR /app
COPY requirements.txt .
RUN pip install --upgrade pip && pip install -r requirements.txt

COPY app ./app
COPY knowledge ./knowledge
COPY scripts ./scripts

# Fail the build if Intel Extension for Scikit-learn cannot patch scikit-learn (oneDAL inactive).
RUN python scripts/check_sklearnex.py --strict

RUN useradd --create-home --uid 10001 fleet && mkdir -p /data && chown -R fleet /data /app
USER fleet
VOLUME ["/data"]
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8080/api/v1/health', timeout=4); sys.exit(0)"

# One worker process: the scoring loop, LLM queue and SSE broker live in-process.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers"]
