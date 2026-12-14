FROM python:3.13-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1 TMPDIR=/data/tmp
ARG VCS_REF=unknown
LABEL org.opencontainers.image.title="Payroll Distributor" org.opencontainers.image.revision="$VCS_REF"
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && groupadd --gid 10001 payroll \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin payroll \
    && mkdir -p /data/spool /data/tmp /app/config /app/certs \
    && chown -R 10001:10001 /data /app/config /app/certs \
    && chmod 700 /data /data/spool /data/tmp
COPY app/ /app/app/
USER 10001:10001
EXPOSE 8080
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1", "--no-access-log", "--timeout-graceful-shutdown", "15"]
