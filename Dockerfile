FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY src ./src
COPY sites.json ./
RUN useradd -m -r -s /usr/sbin/nologin appuser && mkdir -p /data/covers && chown -R appuser:appuser /app /data
USER appuser
CMD ["gunicorn", "-b", "0.0.0.0:8099", "--workers", "1", "--threads", "6", "--timeout", "120", "src.app:app"]
