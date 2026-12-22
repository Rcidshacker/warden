# One image for both processes; infra/fly/*.toml picks the command. No secret is ever copied or passed into a layer.
FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14
COPY --from=ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f /uv /bin/uv

ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1
WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project --no-cache

# The install stays editable: the agents find skills/ relative to src/.
COPY src ./src
COPY skills ./skills
RUN uv sync --frozen --no-dev --no-cache

RUN useradd --uid 10001 --create-home warden
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
USER warden
