FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && python -m pip check \
    && python -c "import aiogram, aiohttp, cryptography, jwt, PIL; from aiogram.types import InputRichMessage"

COPY . .
RUN mkdir -p /app/data

CMD ["python", "main.py"]
