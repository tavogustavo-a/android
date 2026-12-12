FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app

ENV APP_ENV=production \
    DATA_DIR=/app/data \
    PANEL_HOST=0.0.0.0 \
    PANEL_PORT=8080

RUN mkdir -p /app/data
EXPOSE 8080
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
