FROM python:3.11.11-slim-bullseye

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

RUN mkdir -p /app/media/recordings /app/record/data

EXPOSE 8000

CMD ["python", "manage.py", "runserver", "0.0.0.0:8000"]
