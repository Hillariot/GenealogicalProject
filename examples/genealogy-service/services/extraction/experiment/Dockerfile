FROM python:3.12.12-slim-bookworm

ARG TORCH_FLAVOR=cpu
RUN case "${TORCH_FLAVOR}" in cpu|cu126) ;; *) exit 2 ;; esac \
    && python -m pip install --no-cache-dir --index-url "https://download.pytorch.org/whl/${TORCH_FLAVOR}" "torch==2.12.0+${TORCH_FLAVOR}"

WORKDIR /opt/istoki
COPY services/extraction/experiment/requirements.txt ./
COPY services/recognition ./recognition
COPY services/extraction/pyproject.toml ./extraction/
COPY services/extraction/src ./extraction/src
COPY services/extraction/experiment/kozlovka-gold.json ./
RUN python -m pip install --no-cache-dir -r requirements.txt ./recognition ./extraction \
    && python -m pip check

ENV HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 TOKENIZERS_PARALLELISM=false \
    OMP_NUM_THREADS=2 MKL_NUM_THREADS=2 ISTOKI_NLP_PROVIDER=natasha
USER 10001:10001
CMD ["python", "-m", "uvicorn", "genealogy_extraction.nlp_service:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1", "--limit-concurrency", "4", "--no-access-log"]
