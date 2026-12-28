# The only way out for the API and the worker. It passes TLS through without opening it.
FROM alpine:3.25@sha256:deacde40308b959536d03736c06b3d40e090189155a25fe244ec5c606cf9dc2e
# socat is only used by compose.perforce.yaml.
RUN apk add --no-cache squid socat
COPY --chmod=755 deploy/egress/start.sh /start.sh
USER squid
EXPOSE 3128
ENTRYPOINT ["/start.sh"]
