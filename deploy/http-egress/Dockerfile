ARG NORA_CI_IMAGE_PREFIX
FROM ${NORA_CI_IMAGE_PREFIX}golang:1.27.4-alpine@sha256:70bd7ddea8b6cbe5d6943cde279d6b67feb10cc924fb9100d1d8757c1575b280 AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download && go mod verify
COPY main.go ./
RUN CGO_ENABLED=0 go build -mod=readonly -trimpath -ldflags='-s -w' -o /http-egress .
FROM gcr.io/distroless/static:nonroot@sha256:8ce6dd87e9823c5b48dcfb2c8604714ccb351ce59607327bcc4957448da279b5
COPY --from=build /http-egress /http-egress
USER 65532:65532
EXPOSE 4750
ENTRYPOINT ["/http-egress"]
