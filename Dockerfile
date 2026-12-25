FROM python:3.12-slim
WORKDIR /app
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --system --uid 10001 twiggy && mkdir /storage && chown twiggy /storage
COPY backend/ backend/
COPY data/*.json data/
ENV DB_PATH=/storage/twiggy.db PORT=8000 PYTHONUNBUFFERED=1
USER twiggy
VOLUME ["/storage"]
CMD ["sh","-c","exec python -m uvicorn backend.main:app --host 0.0.0.0 --port \"$PORT\""]
