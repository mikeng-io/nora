# Nora's own image as a function on AWS Lambda. Build the image of the repository's own Dockerfile
# as `nora` and the web app's of deploy/portal as `nora-portal` first, both for ARM; this adds how a
# function starts, and changes nothing of theirs.
ARG NORA_IMAGE=nora
ARG PORTAL_IMAGE=nora-portal
FROM public.ecr.aws/awsguru/aws-lambda-adapter:1.1.0@sha256:17cfd08eff1dfea3f6a9a1e9c65fdac80aa4919b6085e746615530f43f57d2f1 AS adapter
FROM ${PORTAL_IMAGE} AS portal
FROM ${NORA_IMAGE}

# It hands each call of the function to a web server on port 8080: Nora's own, or start.py's.
COPY --from=adapter /lambda-adapter /opt/extensions/lambda-adapter
ENV AWS_LWA_READINESS_CHECK_PATH=/live
# AWS ends a start after 10 seconds and begins it again. With this a longer one goes on instead.
ENV AWS_LWA_ASYNC_INIT=true

# The pages, their server and its settings, for the function that serves them.
COPY --from=portal /srv /srv
COPY --from=portal /etc/caddy/Caddyfile /etc/caddy/
COPY --from=portal /usr/bin/caddy /opt/nora/caddy
# With a mode, because a checkout under a strict umask gives files that only their owner can read.
COPY --chmod=644 start.py door.caddy /opt/nora/
# A function's disk is read-only, so whatever is left out here is compiled again by every cold start.
# Python's own library is in it, because its image has none compiled. Unchecked, so that no file's
# date, which AWS may change, can make a compiled one count as old.
USER root
RUN ["/app/.venv/bin/python", "-m", "compileall", "-q", "-f", "-j", "0", "--invalidation-mode", "unchecked-hash", "/usr/local/lib/python3.12", "/app/nora", "/app/plugins", "/app/.venv/lib"]
USER nora

ENTRYPOINT ["/app/.venv/bin/python", "/opt/nora/start.py"]
CMD ["nora.app.public_door_process"]
