# The only way out for the API and the worker. It passes TLS through without opening it.
FROM alpine:3.22@sha256:49340b346798875b5592e5d420241f2f9cfba5f47e62ebb1446a1b34734e898f
# socat is only used by compose.perforce.yaml.
RUN apk add --no-cache squid socat
COPY --chmod=755 deploy/egress/start.sh /start.sh
USER squid
EXPOSE 3128
ENTRYPOINT ["/start.sh"]
