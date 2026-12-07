# syntax=docker/dockerfile:1
FROM python:3.11.14-slim-bookworm AS dependencies
ENV PIP_NO_CACHE_DIR=1
WORKDIR /build
COPY pyproject.toml README.md requirements.lock ./
COPY src/ ./src/
RUN python -m pip wheel --wheel-dir /wheels -c requirements.lock '.[data,solver,ocr,vision]'

FROM python:3.11.14-slim-bookworm AS runtime-base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    SBC_ENV=production
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 sbc
COPY --from=dependencies /wheels /wheels
RUN python -m pip install --no-index --find-links=/wheels 'sbc-vision[data,solver,ocr,vision]' \
    && rm -rf /wheels
WORKDIR /app
COPY scripts/prepare_api_demo.py ./scripts/prepare_api_demo.py
COPY data/fixtures/club.synthetic.json data/fixtures/solver.synthetic.json ./data/fixtures/
RUN mkdir -p /app/data/processed && chown -R sbc:sbc /app/data/processed
USER sbc
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)"
CMD ["uvicorn", "sbc_vision.api.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]

FROM runtime-base AS vision
# Les poids de la release sont intégrés à la construction et vérifiés par leur SHA-256.
ADD --chmod=0444 --checksum=sha256:ca7328d36a63f11c20c01ea6547cd388d3153e6f146fd9f5dc9a8b9257d25167 \
    https://github.com/rayanmzr/SBC-Vision/releases/download/modeles-v1/yolo26s-easysbc-ft-s0.onnx /app/models/yolo26s-easysbc-ft-s0.onnx
ENV SBC_PERCEPTION_MODE=detector \
    SBC_DETECTOR=yolo:/app/models/yolo26s-easysbc-ft-s0.onnx \
    SBC_CARD_LAYOUT=club-list \
    SBC_OCR_MODE=tesseract-regions

FROM runtime-base AS runtime
