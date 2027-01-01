# The one image of the three voice services: `stt`, `voice-sidecar` and `voice-wake`. Each runs in
# a container of its own, which Compose names by `entrypoint` and `working_dir`, with its own
# dependencies: nothing here is Nora's, and the two Python services share no packages.
#
# The context is deploy/. What is copied below is what is fingerprinted in
# scripts/release_bundle.py (`INPUT_TREES`).

# ── llama.cpp for stt, for the processor and for Vulkan ─────────────────────────────────────────
FROM python:3.12-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS llama-build
RUN apt-get update && apt-get install -y --no-install-recommends git cmake g++ ninja-build libvulkan-dev glslc spirv-headers glslang-dev && rm -rf /var/lib/apt/lists/*
RUN git init /src && cd /src && git remote add origin https://github.com/ggml-org/llama.cpp.git && git fetch --depth=1 origin 78ffbaa18533c2ed51eab2ef5ae0702330efc3e9 && git checkout FETCH_HEAD
RUN set -e; for device in cpu vulkan; do \
      if [ "$device" = vulkan ]; then vk=ON; else vk=OFF; fi; \
      cmake -S /src -B /build/$device -G Ninja -DCMAKE_BUILD_TYPE=Release \
        -DGGML_NATIVE=OFF -DGGML_VULKAN=$vk -DGGML_CUDA=OFF -DLLAMA_CURL=OFF \
        -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_SERVER=ON \
        -DLLAMA_USE_PREBUILT_UI=OFF \
        -DCMAKE_INSTALL_RPATH='$ORIGIN' && \
      cmake --build /build/$device --target llama-server -j 4 && \
      mkdir -p /out/$device && cp -a /build/$device/bin/llama-server /build/$device/bin/*.so* /out/$device/; \
    done

# ── The audio controller's locked packages and its source ───────────────────────────────────────
FROM node:24-trixie-slim@sha256:fc3d17e5f2086c620cceb5410af6a7b1e44e6e3079865fbd991101784c896fe6 AS sidecar-build
# @discordjs/opus is compiled where it has nothing ready for this Node, processor or glibc. The
# compiler stays in this stage.
RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 make g++ \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/voice-sidecar
COPY voice-sidecar/package.json voice-sidecar/package-lock.json ./
RUN npm ci --omit=dev
COPY voice-sidecar/contract.json ./
COPY voice-sidecar/src/ ./src/
COPY voice-sidecar/spike.mjs voice-sidecar/consume.mjs voice-sidecar/smoke_test.mjs ./

# ── What runs ───────────────────────────────────────────────────────────────────────────────────
FROM python:3.12-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76

# curl runs the healthchecks. ffmpeg plays music, and opens the voice notes that soundfile cannot
# (audio/mp4, which Signal often sends). libatomic1 is node's.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ffmpeg libvulkan1 mesa-vulkan-drivers vulkan-tools libatomic1 \
    && rm -rf /var/lib/apt/lists/*

# Patched embedded TLS roots; avoid the base image pip network bootstrap.
COPY --from=ghcr.io/astral-sh/uv:0.13.4@sha256:9f130421e930bfbdc563c00740466603f8723158e90297d07957c2294640262b /uv /uvx /usr/local/bin/

# uid/gid 1000, as every other service of this project. The folders that volumes cover are made
# here, since an empty named volume takes the owner it finds: without it the first download of a
# model, or the first desired state of the audio controller, fails with EACCES.
RUN groupadd --gid 1000 stt \
    && useradd --uid 1000 --gid 1000 --create-home --home-dir /home/stt \
       --shell /usr/sbin/nologin stt \
    && install -d -o stt -g stt /app /app/stt /app/voice-wake /var/lib/audio-controller \
       /home/stt/.cache /home/stt/.cache/modelscope /home/stt/.cache/huggingface

COPY --from=llama-build /out/ /opt/llama/
COPY --from=sidecar-build /usr/local/bin/node /usr/local/bin/node
COPY --from=sidecar-build --chown=stt:stt /opt/voice-sidecar /opt/voice-sidecar
# Both were built on another base image: what does not load here stops the build, not a host.
RUN node --version && cd /opt/voice-sidecar && node -e "require('@discordjs/opus')"

USER stt

# torch comes from the CPU index that pyproject.toml names: no CUDA, and some GB less.
WORKDIR /app/stt
COPY --chown=stt:stt stt/pyproject.toml stt/uv.lock ./
RUN uv sync --frozen --no-dev
COPY --chown=stt:stt stt/server.py stt/config_toml.py stt/log_line.py stt/qwen.py ./

# The wake model, and the clip its self-test hears at each start, are part of the image. The model
# is at /app/models, where config.toml's `[speech.wake] model_path` has it.
WORKDIR /app/voice-wake
COPY --chown=stt:stt voice-wake/pyproject.toml voice-wake/uv.lock ./
RUN uv sync --frozen --no-dev
COPY --chown=stt:stt voice-wake/wakegate ./wakegate
COPY --chown=stt:stt voice-wake/selftest ./selftest
COPY --chown=stt:stt voice-wake/models /app/models

WORKDIR /app
