# The image Vero's code runner (python_run) uses. Build it on the host once:
#   docker build -t vero-python-runner:1 backend/sandbox/python-runner
# Each run is a fresh container with no network, a read-only root, no capabilities, an
# unprivileged user and CPU/memory/pids/time limits (agent/tools/code.py). This image only
# provides the libraries; the limits come from `docker run`.
FROM python:3.12-slim

RUN pip install --no-cache-dir \
        "pandas==2.2.3" \
        "numpy==2.1.3" \
        "matplotlib==3.9.2" \
        "openpyxl==3.1.5" \
    && python -c "import matplotlib; matplotlib.use('Agg'); import matplotlib.pyplot, pandas, openpyxl" \
    && rm -rf /root/.cache

ENV MPLBACKEND=Agg \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# "nobody": the container never runs as root (docker run --user sets it again anyway).
USER 65534:65534
WORKDIR /out
