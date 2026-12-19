FROM python:3.12-slim

WORKDIR /app

COPY service_a/requirements.txt .

RUN pip install --no-cache-dir -r requirements.txt

COPY common ./common

COPY service_a/app ./app

COPY service_b/worker.py ./worker.py

COPY tests ./tests

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]