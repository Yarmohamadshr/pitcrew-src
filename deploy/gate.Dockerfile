# The Action Gate: the ONLY PitCrew service that holds secrets, and the only public one.
# Build context = repo root:  fly deploy --config deploy/gate.fly.toml --dockerfile deploy/gate.Dockerfile --remote-only .
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app
WORKDIR /app
COPY requirements.txt .
# The gate runs no agents and makes no videos: skip ADK, Playwright and pytest (smaller, fewer CVEs).
RUN grep -vE '^(google-adk|playwright|pytest)==' requirements.txt > /tmp/req.txt \
 && pip install --no-cache-dir -r /tmp/req.txt
COPY contract/ contract/
COPY data/ data/
COPY gate/ gate/
COPY deploy/serve.py deploy/serve.py
RUN useradd --create-home pitcrew && chown -R pitcrew /app
USER pitcrew
EXPOSE 8080
# No --forwarded-allow-ips "*": a visitor could fake X-Forwarded-For. The rate limit reads Fly-Client-IP,
# which Fly's proxy sets itself (gate/guards.py: client_ip).
CMD ["python", "deploy/serve.py", "gate.app:app", "8080"]   # IPv4 (Fly proxy, checks) + IPv6 (.internal)
