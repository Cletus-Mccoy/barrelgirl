# barrelgirl: the renderer and the runners of the LLM bench. The report page is a static file
# the host serves; this image renders it and runs the suites. No web server inside.
ARG PYTHON_IMAGE=python:3.14-slim-bookworm
FROM ${PYTHON_IMAGE}
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends curl jq ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir pyyaml requests
WORKDIR /app
COPY barrelgirl /app/barrelgirl
COPY docs /app/docs
RUN chmod +x /app/barrelgirl/waitrun.sh
ENV PATH="/app/barrelgirl:${PATH}"
# Default: render the report page from a results directory mounted at /results.
ENTRYPOINT ["python3", "/app/barrelgirl/history.py"]
CMD ["/results"]
