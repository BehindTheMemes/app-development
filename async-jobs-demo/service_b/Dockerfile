FROM python:3.12-slim

WORKDIR /app

COPY service_b/requirements.txt .

RUN pip install --no-cache-dir -r requirements.txt

COPY common ./common

COPY service_b/worker.py .

CMD ["python", "-u", "worker.py"]