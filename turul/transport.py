"""Private endpoints can be anchored to an operator-supplied CA, never a profile flag."""

import os
import ssl
from functools import lru_cache


def tls():
    return _trust(os.environ.get("TURUL_CA_FILE"))


@lru_cache(maxsize=4)
def _trust(ca_file):
    return ssl.create_default_context(cafile=ca_file)
