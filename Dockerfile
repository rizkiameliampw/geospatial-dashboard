FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    GDAL_CACHEMAX=256 \
    GDAL_NUM_THREADS=2 \
    VSI_CACHE=TRUE \
    VSI_CACHE_SIZE=268435456

WORKDIR /app

# Install GDAL runtime & curl for fetching local MapLibre vendor assets if needed
RUN apt-get update && apt-get dist-upgrade -y --no-install-recommends && \
    apt-get install -y --no-install-recommends \
    gdal-bin \
    libgdal-dev \
    libexpat1 \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade "pip>=26.2.0" && \
    pip install --no-cache-dir -r requirements.txt

# Optional Hexagon ERDAS ECW SDK hook (auto-activates if SDK files are placed in ecw-sdk/)
COPY ecw-sdk/ /app/ecw-sdk/
RUN sed -i 's/\r$//' /app/ecw-sdk/install_ecw_if_present.sh && \
    chmod +x /app/ecw-sdk/install_ecw_if_present.sh && \
    bash /app/ecw-sdk/install_ecw_if_present.sh

COPY . .

# Ensure vendor MapLibre GL JS/CSS & Noto Sans Bold PBF glyphs exist locally inside container
RUN mkdir -p "/app/static/vendor/fonts/Noto Sans Bold" /data/orthophoto /data/tile-cache /data/uploads && \
    if [ ! -s /app/static/vendor/maplibre-gl.js ]; then \
      curl -fsSL https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.js -o /app/static/vendor/maplibre-gl.js && \
      curl -fsSL https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.css -o /app/static/vendor/maplibre-gl.css; \
    fi && \
    if [ ! -s "/app/static/vendor/fonts/Noto Sans Bold/0-255.pbf" ]; then \
      curl -fsSL "https://demotiles.maplibre.org/font/Noto%20Sans%20Bold/0-255.pbf" -o "/app/static/vendor/fonts/Noto Sans Bold/0-255.pbf" && \
      curl -fsSL "https://demotiles.maplibre.org/font/Noto%20Sans%20Bold/256-511.pbf" -o "/app/static/vendor/fonts/Noto Sans Bold/256-511.pbf"; \
    fi

EXPOSE 8105

CMD ["gunicorn", "--bind", "0.0.0.0:8105", "--workers", "2", "--threads", "4", "--worker-class", "gthread", "--timeout", "180", "app:app"]
