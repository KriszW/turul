# syntax=docker/dockerfile:1
# The server. Build it from the repository's root:
#
#   docker build -f deploy/Dockerfile -t turul-server .
#
# Two optional parts are not Turul's to distribute, so they are downloaded when asked for:
#
#   --build-arg PERFORCE=yes   the p4 client, for Perforce sources (accepts its licence)
#   --build-arg COPILOT=yes    the Copilot runtime, for models with "sdk: copilot"

ARG PERFORCE=no
ARG COPILOT=no

FROM python:3.15-slim-bookworm@sha256:d774b04182cb28e408cc2857045ca7de23fcd4e813e901ea7c7038c0f43c8017 AS packages
COPY deploy/requirements.txt /requirements.txt
RUN python -m venv /opt/turul \
    && /opt/turul/bin/pip install --no-cache-dir --require-hashes --only-binary :all: \
        --disable-pip-version-check -q -r /requirements.txt \
    && mkdir -p /extras/bin /extras/copilot

FROM packages AS perforce-no
FROM packages AS perforce-yes
ARG P4_SHA256=fdd1031127413f21f884a5ef7bd36dc3722f300561f33528bf9863a580e50ca1
ADD --chmod=755 --checksum=sha256:${P4_SHA256} \
    https://cdist2.perforce.com/perforce/r24.2/bin.linux26x86_64/p4 /extras/bin/p4

FROM packages AS copilot-no
FROM packages AS copilot-yes
# The SDK verifies the download against the release's checksums.
RUN COPILOT_CLI_EXTRACT_DIR=/extras/copilot /opt/turul/bin/python -m copilot download-runtime \
    && chmod -R a+rX /extras/copilot

FROM perforce-${PERFORCE} AS perforce
FROM copilot-${COPILOT} AS copilot

FROM python:3.15-slim-bookworm@sha256:d774b04182cb28e408cc2857045ca7de23fcd4e813e901ea7c7038c0f43c8017
RUN useradd --uid 10001 --user-group --no-create-home --home-dir /tmp --shell /usr/sbin/nologin turul
COPY --from=packages /opt/turul /opt/turul
COPY --from=perforce /extras/bin/ /usr/local/bin/
COPY --from=copilot /extras/copilot/ /opt/copilot/
COPY turul /app/turul
COPY LICENSE /app/LICENSE
RUN printf '#!/bin/sh\nexec /opt/turul/bin/python -m turul.main "$@"\n' > /usr/local/bin/turul-server \
    && chmod 755 /usr/local/bin/turul-server \
    && /opt/turul/bin/python -m compileall -q /app/turul
ENV PYTHONPATH=/app \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    COPILOT_CLI_EXTRACT_DIR=/opt/copilot \
    COPILOT_SKIP_CLI_DOWNLOAD=true
WORKDIR /app
USER 10001:10001
EXPOSE 8080
ENTRYPOINT ["turul-server"]
