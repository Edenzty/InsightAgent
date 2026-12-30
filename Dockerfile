FROM python:3.11-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1 \
    HF_HUB_OFFLINE=1 LANGSMITH_TRACING=false HOME=/tmp
WORKDIR /opt/build
COPY requirements-lock.txt pyproject.toml ./
COPY insight_agent/*.py insight_agent/*.json ./insight_agent/
COPY insight_agent/seed/*.md ./insight_agent/seed/
COPY insight_agent/web/ ./insight_agent/web/
RUN python -m pip install --no-cache-dir -c requirements-lock.txt . \
    && python -m pip check \
    && mkdir -p /srv/insight/data \
    && chown 10001:10001 /srv/insight/data
WORKDIR /srv/insight
USER 10001:10001
EXPOSE 8782
HEALTHCHECK --interval=10s --timeout=4s --start-period=15s --retries=6 \
    CMD ["python","-c","import urllib.request; urllib.request.urlopen('http://127.0.0.1:8782/api/config', timeout=3).close()"]
CMD ["python","-m","uvicorn","insight_agent.app:create_app","--factory","--host","0.0.0.0","--port","8782","--no-proxy-headers","--no-access-log"]
