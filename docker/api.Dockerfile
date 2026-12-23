# The web API. The same image serves the internal and the demo environment; settings decide.
# It holds public code and public settings only (see .dockerignore).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN useradd --system --uid 10001 --no-create-home app

WORKDIR /app/backend
COPY backend/ ./
COPY config/ /app/config/
RUN pip install --no-cache-dir -c constraints.txt -e .

USER app
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=5s --start-period=20s --retries=6 CMD \
  ["python", "-c", "import os, urllib.request as u; u.urlopen(f\"http://127.0.0.1:{os.environ.get('API_PORT', 8000)}/api/v1/health\", timeout=4)"]
CMD ["python", "-m", "dmvma_intel.api"]
