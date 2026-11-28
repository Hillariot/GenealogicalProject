#!/bin/sh
set -eu
case "$1" in
    none) extra=; packages= ;;
    tesseract) extra=; packages=tesseract-ocr ;;
    rapidocr) extra='[rapidocr]'; packages=libgomp1 ;;
    rapidocr,tesseract) extra='[rapidocr]'; packages='libgomp1 tesseract-ocr' ;;
    paddle) extra='[paddle]'; packages='libgomp1 libgl1 libglib2.0-0' ;;
    easyocr) extra='[easyocr]'; packages=libgomp1 ;;
    metric) extra='[metric]'; packages=libgomp1 ;;
    generative) extra='[generative]'; packages=libgomp1 ;;
    *) printf 'Unsupported OCR_COMPONENTS: %s\n' "$1" >&2; exit 2 ;;
esac

if [ -n "$packages" ]; then
    apt-get update
    # Provider selection above restricts the package list to these fixed names.
    apt-get install -y --no-install-recommends $packages
    rm -rf /var/lib/apt/lists/*
fi
python -m pip install --no-build-isolation --only-binary=:all: --no-binary=antlr4-python3-runtime \
    -c /opt/locks/requirements.lock -c /opt/locks/requirements-rapidocr.lock \
    "/opt/genealogy-ocr$extra"
python -m pip check
