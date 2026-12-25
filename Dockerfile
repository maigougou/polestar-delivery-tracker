FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends tzdata ca-certificates openssl \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 polestar-bot \
    && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /var/lib/polestar-bot \
        --shell /usr/sbin/nologin polestar-bot \
    && install -d -m 0700 -o 10001 -g 10001 /etc/polestar-bot /var/lib/polestar-bot \
    && touch /etc/polestar-bot/.volume /var/lib/polestar-bot/.volume

WORKDIR /opt/polestar-bot
COPY polestar_bot/*.py ./polestar_bot/
COPY polestar_bot/static/ ./polestar_bot/static/
# Source files copied from SMB may only be readable by their owner.
RUN chmod 0755 polestar_bot polestar_bot/static \
    && chmod 0644 polestar_bot/*.py polestar_bot/static/*
USER 10001:10001
EXPOSE 8787/tcp 8789/tcp
ENTRYPOINT ["python", "-B", "-m", "polestar_bot"]
CMD ["--setup"]
