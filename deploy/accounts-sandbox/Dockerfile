# The accounts sandbox (docs/design/social/accounts.md): the image its sbx microVM boots, with
# OpenCLI, one Chrome and nothing of Nora's. `nora-accounts build` builds it and loads it into sbx;
# the host's Docker never runs it. Chrome and OpenCLI are bumped here, by a release.
FROM node:24-trixie-slim@sha256:fc3d17e5f2086c620cceb5410af6a7b1e44e6e3079865fbd991101784c896fe6
ARG CHROME_VERSION=157.0.8103.38-1
ARG CHROME_SHA256=a62b277dc03da2cff50cc04589deb66f6875be339c066d46adb49b49eedb629d
ARG OPENCLI_VERSION=2.2.0
RUN apt-get -o Acquire::Retries=3 update \
    && apt-get -o Acquire::Retries=3 install -y --no-install-recommends \
        ca-certificates curl fonts-noto-cjk fonts-noto-color-emoji fonts-noto-core procps python3 \
        sudo x11vnc xvfb \
    && curl -fsSLo /tmp/chrome.deb "https://dl.google.com/linux/chrome/deb/pool/main/g/google-chrome-stable/google-chrome-stable_${CHROME_VERSION}_amd64.deb" \
    && echo "${CHROME_SHA256}  /tmp/chrome.deb" | sha256sum -c - \
    && apt-get install -y --no-install-recommends /tmp/chrome.deb \
    && rm -rf /tmp/chrome.deb /var/lib/apt/lists/* \
    && mkdir -p /tmp/.X11-unix && chmod 1777 /tmp/.X11-unix
RUN npm install -g "@jackwener/opencli@${OPENCLI_VERSION}" && npm cache clean --force
# OpenCLI's own extension comes from the Chrome web store, which also updates it: it has no pin.
COPY chrome-policy.json /etc/opt/chrome/policies/managed/nora.json
RUN useradd -m -u 1500 box
COPY accountsd.py /opt/accounts/accountsd.py
USER box
WORKDIR /home/box
