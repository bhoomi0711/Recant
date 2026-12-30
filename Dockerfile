FROM python:3.13-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY recant recant
COPY benchmark benchmark
# Compile the code and build the synthetic airline now, because the host has a tenth of a CPU.
RUN python -m compileall -q recant \
 && python -c "from pathlib import Path; from recant.demo.generate import build; build(Path('/app/template'))" \
 && useradd --create-home recant

USER recant
ENV HOST=0.0.0.0 RECANT_TEMPLATE=/app/template RECANT_ROOT=/tmp/recant PYTHONUNBUFFERED=1
CMD ["python", "-m", "recant.server"]
