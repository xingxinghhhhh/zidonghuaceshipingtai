FROM python:3.11-slim
WORKDIR /workspace
COPY pyproject.toml ./
COPY alembic.ini ./
COPY backend ./backend
COPY worker ./worker
COPY fixtures ./fixtures
COPY contracts ./contracts
COPY runtime ./runtime
COPY e2e ./e2e
RUN pip install --no-cache-dir . "psycopg[binary]>=3.2,<4"
RUN useradd --create-home --uid 10001 testops
RUN mkdir -p /data/artifacts && chown -R testops:testops /data
USER testops
