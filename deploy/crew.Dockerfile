# The crew: the agents. PRIVATE (no public address) and holds no key that can spend money or act.
# Build context = repo root:  fly deploy --config deploy/crew.fly.toml --dockerfile deploy/crew.Dockerfile --remote-only .
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app
WORKDIR /app
COPY requirements.txt .
RUN grep -vE '^(stripe|playwright|pytest)==' requirements.txt > /tmp/req.txt \
 && pip install --no-cache-dir -r /tmp/req.txt
COPY contract/ contract/
COPY data/ data/
COPY crew/ crew/
COPY deploy/serve.py deploy/serve.py
RUN useradd --create-home pitcrew && mkdir -p site drafts && chown -R pitcrew /app
USER pitcrew
EXPOSE 8081
CMD ["python", "deploy/serve.py", "crew.main:app", "8081"]   # IPv4 (Fly proxy, checks) + IPv6 (.internal)
