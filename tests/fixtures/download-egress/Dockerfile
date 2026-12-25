ARG NORA_CI_IMAGE_PREFIX
FROM ${NORA_CI_IMAGE_PREFIX}python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg iproute2 openssl util-linux \
    && rm -rf /var/lib/apt/lists/*
RUN mkdir /control && chmod 0777 /control
COPY yt_dlp /usr/local/lib/python3.12/site-packages/yt_dlp
# The probe's user may not write here, so without this each of its 30 starts compiles it again.
RUN python3 -m compileall -q -j 0 /usr/local/lib/python3.12/site-packages/yt_dlp
COPY public-download.py /repo/app/scripts/public-download.py
COPY probe_public_download.py /repo/tests/integration/probe_public_download.py
ENV HOME=/tmp
CMD ["sh", "-c", "exec setpriv --reuid 1000 --regid 1000 --clear-groups python3 /repo/tests/integration/probe_public_download.py"]
