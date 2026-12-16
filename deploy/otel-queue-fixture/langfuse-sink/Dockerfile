ARG NORA_CI_IMAGE_PREFIX
FROM ${NORA_CI_IMAGE_PREFIX}python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
# Stdlib only — the collector's otlp_http exporter sends OTLP/JSON, so this
# image installs nothing and pins nothing but the base (the same verified
# trixie digest every other Python image here uses).
COPY sink.py /srv/sink.py
EXPOSE 4318
CMD ["python", "/srv/sink.py"]
