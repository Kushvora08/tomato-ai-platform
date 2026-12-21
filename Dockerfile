FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml .
COPY tomato ./tomato
COPY web ./web
RUN pip install --no-cache-dir .
ENV PYTHONUNBUFFERED=1
CMD ["tomato-gateway"]
