FROM debian:bookworm-slim@sha256:8fc23199a66929a35c183c2592c022cd5a99f07fd512fc0e1b9cee4b7329fe2c
RUN apt-get update -qq && apt-get install -y --no-install-recommends git jq >/dev/null && ! command -v python3
USER 10001:10001
WORKDIR /tmp
