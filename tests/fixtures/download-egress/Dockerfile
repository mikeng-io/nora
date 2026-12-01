FROM python:3.15-slim-trixie@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg iproute2 openssl util-linux \
    && rm -rf /var/lib/apt/lists/*
RUN mkdir /control && chmod 0777 /control
COPY yt_dlp /usr/local/lib/python3.12/site-packages/yt_dlp
COPY public-download.py /repo/app/scripts/public-download.py
COPY probe_public_download.py /repo/tests/integration/probe_public_download.py
ENV HOME=/tmp
CMD ["sh", "-c", "exec setpriv --reuid 1000 --regid 1000 --clear-groups python3 /repo/tests/integration/probe_public_download.py"]
