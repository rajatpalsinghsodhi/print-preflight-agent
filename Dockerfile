FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ENV HOST=0.0.0.0
# Render/local default 8000; Hugging Face Spaces expects 7860 (set PORT=7860 there).
ENV PORT=8000
EXPOSE 8000
EXPOSE 7860

CMD ["python", "serve.py"]
