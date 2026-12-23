#!/bin/sh
set -e

SDK_DIR="/app/ecw-sdk"

# Check if shared libraries libNCSEcw.so* were placed directly in ecw-sdk/
if ls "$SDK_DIR"/libNCSEcw.so* >/dev/null 2>&1; then
    echo "[ECW-SDK] Found libNCSEcw.so* in ecw-sdk/. Installing shared libraries..."
    cp -a "$SDK_DIR"/libNCSEcw.so* /usr/local/lib/
    if ls "$SDK_DIR"/gdal_ECW_JP2ECW.so* >/dev/null 2>&1; then
        GDAL_PLUGINS_DIR=$(gdal-config --plugindir)
        mkdir -p "$GDAL_PLUGINS_DIR"
        cp -a "$SDK_DIR"/gdal_ECW_JP2ECW.so* "$GDAL_PLUGINS_DIR/"
        echo "[ECW-SDK] Installed GDAL ECW plugin into $GDAL_PLUGINS_DIR"
    fi
    ldconfig
else
    echo "[ECW-SDK] No proprietary libNCSEcw.so found in ecw-sdk/. Standard GDAL drivers (GeoTIFF/COG, MBTiles, JP2OpenJPEG, PNG, WebP) are active."
fi
