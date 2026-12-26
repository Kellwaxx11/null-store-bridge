FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py storage.py cookie_store.py upstream.py refresh_worker.py prefetch.py sites.json ./
CMD ["gunicorn", "-b", "0.0.0.0:8099", "--workers", "1", "--threads", "6", "--timeout", "120", "app:app"]
