FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && python -m playwright install --with-deps --only-shell chromium \
    && apt-get install -y --no-install-recommends fonts-noto-cjk fonts-stix \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 10001 workbench \
    && mkdir -p /app/data /app/logs \
    && chown -R workbench:workbench /app

COPY main.py app_logging.py auth.py manage_accounts.py batch_analysis.py batch_store.py case_store.py db.py pdf_export.py start.sh ./
COPY student_api.py student_stage_review.py student_store.py ./
COPY practice_api.py practice_store.py ./
COPY admin_api.py admin_store.py ai_usage.py ai_usage_store.py ./
COPY providers/ ./providers/
COPY web/dist/ ./web/dist/

USER workbench
CMD ["bash", "./start.sh"]
