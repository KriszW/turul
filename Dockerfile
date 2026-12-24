FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/* && useradd -m -u 12001 turul
WORKDIR /app
COPY pyproject.toml .
COPY turul/__init__.py turul/
COPY turul/inference/requirements.txt inference.txt
COPY turul/intelligence/requirements.txt intelligence.txt
COPY turul/providers/requirements.txt providers.txt
RUN pip install --no-cache-dir . -r inference.txt -r intelligence.txt -r providers.txt && pip check
COPY turul turul
USER turul
CMD ["python", "-m", "uvicorn", "turul.api:app", "--host", "0.0.0.0", "--no-access-log"]
