"""Run inside the drill's API container, against its private relay only."""

import socket
import ssl

context = ssl.create_default_context(cafile="/trust/ca.pem")
with (
    socket.create_connection(("relay", 443), timeout=5) as raw,
    context.wrap_socket(raw, server_hostname="upstream.test") as connection,
):
    assert connection.getpeercert()

for unknown in ("unlisted.test", "upstream.test.other"):
    with socket.create_connection(("relay", 443), timeout=5) as raw:
        try:
            context.wrap_socket(raw, server_hostname=unknown)
        except ssl.SSLCertVerificationError:
            raise AssertionError("Unknown name reached a TLS endpoint") from None
        except (ssl.SSLEOFError, ConnectionResetError):
            continue
        raise AssertionError("Unapproved TLS route accepted")
