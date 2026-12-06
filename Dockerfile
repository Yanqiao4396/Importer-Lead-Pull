# Warekits candidate pipeline: Python 3.15 + Playwright Chromium.
FROM python:3.15-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

WORKDIR /app

# Playwright's bundled Node.js needs libatomic, which the slim image leaves out.
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 \
 && rm -rf /var/lib/apt/lists/*

# Install dependencies first so code edits don't re-download them.
COPY pyproject.toml ./
RUN mkdir -p warekits_candidates && touch warekits_candidates/__init__.py \
 && pip install --upgrade pip \
 && pip install . \
 && python -m playwright install --with-deps chromium \
 && pip uninstall -y warekits-candidates \
 && rm -rf build warekits_candidates *.egg-info   # drop the placeholder so it can't shadow the real code

COPY warekits_candidates ./warekits_candidates
COPY config.example.yaml ./
COPY profiles ./profiles
RUN pip install --no-deps . && rm -rf build *.egg-info

# Mounted at run time: config.yaml, state/, output/, seeds/, secrets/
VOLUME ["/app/state", "/app/output"]

ENTRYPOINT ["warekits"]
CMD ["--help"]
