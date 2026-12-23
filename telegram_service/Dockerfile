FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /app

COPY telegram_service/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY telegram_service ./telegram_service
COPY structured_logging.py production_entry.py worker_activity.py ./

CMD ["python", "-m", "production_entry", "telegram-service", "-m", "telegram_service.worker"]
