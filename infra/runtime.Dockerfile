FROM python:3.11-slim
WORKDIR /workspace
COPY pyproject.toml ./
COPY alembic.ini ./
COPY backend ./backend
COPY worker ./worker
COPY fixtures ./fixtures
COPY runtime ./runtime
COPY contracts ./contracts
RUN pip install --no-cache-dir ".[runtime]" "psycopg[binary]>=3.2,<4"
RUN useradd --create-home --uid 10001 testops
USER testops
CMD ["python", "-m", "runtime.app.server"]
