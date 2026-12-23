FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY tomato ./tomato
COPY scripts ./scripts
ENV PYTHONUNBUFFERED=1
USER nobody
# One image for every service; TOMATO_SERVICE picks which one (compose overrides the command instead).
CMD ["sh", "-c", "exec python -m ${TOMATO_SERVICE:-tomato.gateway}"]
