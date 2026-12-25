# syntax=docker/dockerfile:1
# Linux with everything the test suite can use, including a real Perforce server.
#
#   docker build -f tests/Dockerfile -t turul-tests .
#   docker run --rm turul-tests
#
# Perforce replaces these files when it patches a release. Check the new ones, then
# update the hashes here. Building this image means accepting Perforce's licence.
FROM python:3.12-slim-bookworm

RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

ADD --chmod=755 --checksum=sha256:fdd1031127413f21f884a5ef7bd36dc3722f300561f33528bf9863a580e50ca1 \
    https://cdist2.perforce.com/perforce/r24.2/bin.linux26x86_64/p4 /usr/local/bin/p4
ADD --chmod=755 --checksum=sha256:3bdb02b92ae7ba651b5ac4220d87f099181bb58754c581e2dad54a660ad9bb71 \
    https://cdist2.perforce.com/perforce/r25.1/bin.linux26x86_64/p4d /usr/local/bin/p4d

RUN useradd --create-home tester
WORKDIR /src
RUN chown tester /src
USER tester
ENV PATH=/home/tester/.local/bin:$PATH TURUL_TEST_P4D=/usr/local/bin/p4d

COPY --chown=tester pyproject.toml LICENSE ./
RUN mkdir turul && pip install --no-cache-dir -q -e ".[dev]"
COPY --chown=tester turul turul
COPY --chown=tester lab lab
COPY --chown=tester examples examples
COPY --chown=tester tests tests
COPY --chown=tester clients/openapi.json clients/openapi.json

ENTRYPOINT ["python", "-m", "pytest", "-p", "no:cacheprovider"]
CMD ["-q"]
