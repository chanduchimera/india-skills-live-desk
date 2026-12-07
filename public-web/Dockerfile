# Build from repo root:
#   docker build -f public-web/Dockerfile -t india-skills-web .
#   docker run -p 8080:8080 -e PUBLIC_BASE_URL=https://your-domain india-skills-web

FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1 \
    PUBLIC_WEB_WORKSPACE=/data \
    PORT=8080

COPY public-web/requirements.txt /app/public-web/requirements.txt
RUN pip install --no-cache-dir -r /app/public-web/requirements.txt

COPY public-web /app/public-web
COPY india-day-trader-skill /app/india-day-trader-skill

WORKDIR /app/public-web
EXPOSE 8080
CMD ["sh", "-c", "uvicorn app:app --host 0.0.0.0 --port ${PORT:-8080}"]
