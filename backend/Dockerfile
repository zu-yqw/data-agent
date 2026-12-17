FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.11.6 /uv /bin/uv
WORKDIR /opt/backend
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
ENV PATH="/opt/backend/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1
COPY backend/app app
COPY backend/migrations migrations
COPY backend/migrate.py .
COPY database /opt/database
USER 65532
CMD ["uvicorn","app.main:app","--host","0.0.0.0","--port","8000"]
