FROM python:3.12-slim
WORKDIR /app
COPY feeds.json territories.json sync.py server.py LICENSE ./
COPY public ./public
COPY docs ./docs
ENV PORT=8080 DB_PATH=/app/data.db
EXPOSE 8080
CMD ["sh","-c","python3 sync.py; python3 server.py"]
