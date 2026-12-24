# Nora's own image as a function on AWS Lambda. Build the image of the repository's own Dockerfile
# as `nora` first, for ARM; this adds how a function starts, and changes nothing of hers.
ARG NORA_IMAGE=nora
FROM public.ecr.aws/awsguru/aws-lambda-adapter:1.1.0@sha256:17cfd08eff1dfea3f6a9a1e9c65fdac80aa4919b6085e746615530f43f57d2f1 AS adapter
FROM ${NORA_IMAGE}

# It hands each call of the function to a web server on port 8080: Nora's own, or start.py's.
COPY --from=adapter /lambda-adapter /opt/extensions/lambda-adapter
ENV AWS_LWA_READINESS_CHECK_PATH=/live
# AWS ends a start after 10 seconds and begins it again. With this a longer one goes on instead.
ENV AWS_LWA_ASYNC_INIT=true

COPY start.py /opt/nora/start.py
# A function's disk is read-only, so without this every cold start compiles all of it again.
RUN ["/app/.venv/bin/python", "-m", "compileall", "-q", "/app/nora", "/app/plugins", "/app/.venv/lib"]

ENTRYPOINT ["/app/.venv/bin/python", "/opt/nora/start.py"]
CMD ["nora.app.public_door_process"]
