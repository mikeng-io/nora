ARG NORA_CI_IMAGE_PREFIX
FROM ${NORA_CI_IMAGE_PREFIX}python:3.12-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
# Stdlib only — the collector's otlp_http exporter sends OTLP/JSON, so this
# image installs nothing and pins nothing but the base (the same verified
# trixie digest every other Python image here uses).
COPY sink.py /srv/sink.py
EXPOSE 4318
CMD ["python", "/srv/sink.py"]
