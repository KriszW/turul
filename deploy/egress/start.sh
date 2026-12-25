#!/bin/sh
# Turn TURUL_ALLOWED_ORIGINS into rules for squid. Anything unclear stops the relay.
set -eu
rules=/tmp/squid.conf
fail() { echo "egress: $1" >&2; exit 1; }

cat > "$rules" <<'END'
http_port 3128
pid_filename none
cache deny all
access_log stdio:/dev/stdout
cache_log stdio:/dev/stderr
cache_store_log none
logfile_rotate 0
via off
forwarded_for delete
connect_timeout 10 seconds
read_timeout 15 minutes
shutdown_lifetime 3 seconds
# An allowed name must not be able to point back at this machine or at cloud metadata.
# Other names are refused before they are looked up, because a lookup is a way out too.
acl never dst 127.0.0.0/8 169.254.0.0/16 ::1 fe80::/10 fd00:ec2::254
http_access deny !CONNECT
END

number=0
for origin in $(printf '%s' "${TURUL_ALLOWED_ORIGINS:-}" | tr ',' ' '); do
  rest=${origin#https://}
  [ "$rest" != "$origin" ] || fail "every allowed origin starts with https://"
  rest=${rest%/}
  host=${rest%%:*}
  port=443
  [ "$host" = "$rest" ] || port=${rest#*:}
  case "$host" in ''|.*|-*|*[!A-Za-z0-9.-]*) fail "origin $((number + 1)) has no usable host" ;; esac
  case "$port" in ''|*[!0-9]*) fail "origin $((number + 1)) has no usable port" ;; esac
  number=$((number + 1))
  echo "acl host$number dstdomain -n $host" >> "$rules"
  echo "acl port$number port $port" >> "$rules"
  echo "http_access allow host$number port$number !never" >> "$rules"
done
[ "$number" -gt 0 ] || fail "TURUL_ALLOWED_ORIGINS is not set"
echo "http_access deny all" >> "$rules"
echo "egress: $number origins are allowed" >&2
exec squid -N -f "$rules"
