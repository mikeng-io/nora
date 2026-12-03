FROM signoz/signoz-otel-collector:v0.144.18@sha256:9f414a1217a832410928853e538929ee33dfd28b39bd5603a015f15fa843b39e
USER root
# A fresh exporter queue volume inherits the collector's runtime ownership.
RUN install -d -o 10001 -g 10001 /var/lib/otelcol/storage
USER 10001
