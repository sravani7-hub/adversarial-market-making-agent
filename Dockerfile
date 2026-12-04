FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.lock ./
RUN python -m pip install --no-cache-dir -r requirements.lock && python -m pip check
RUN groupadd -r appuser && useradd -r -g appuser -m appuser
COPY --chown=appuser:appuser src/ ./src/
COPY --chown=appuser:appuser config.yaml ./
RUN mkdir -p /app/output && chown appuser:appuser /app/output
USER appuser
ENTRYPOINT ["python", "-m", "src.agent"]
CMD ["--config", "config.yaml"]
