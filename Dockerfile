FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /srv

COPY requirements.txt .
# Install the pinned dependencies from requirements.txt.
RUN pip install -r requirements.txt

# Copy app/ into /srv/app/ so Uvicorn can import app.main.
# Wirh Workdir /srv, this copies the packageto /srv/app.git
COPY app/ ./app/

EXPOSE 8000
# Use the platform port when provided, with 8000 as the local default.
CMD ["sh", "-c", "python -m uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips=\"*\""]
