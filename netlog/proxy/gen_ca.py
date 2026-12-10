"""Create the proxy's signing CA and the CA bundle that the task container trusts.

mitmproxy writes the CA the same way it does on its first start, so its names,
key size and validity are mitmproxy's defaults. It is written before the proxy
starts because the task container mounts the CA when it starts.

Usage `python gen_ca.py <mitmproxy confdir> <folder the task container mounts>`
"""

import sys
from pathlib import Path

import certifi
from mitmproxy.certs import CertStore
from mitmproxy.options import CONF_BASENAME, KEY_SIZE


def main() -> None:
    confdir, task_ca_dir = Path(sys.argv[1]), Path(sys.argv[2])
    CertStore.create_store(confdir, CONF_BASENAME, KEY_SIZE)
    proxy_ca = (confdir / f"{CONF_BASENAME}-ca-cert.pem").read_bytes()
    (task_ca_dir / "proxy-ca.crt").write_bytes(proxy_ca)
    # The public CAs of certifi plus the proxy's CA, for programs that are
    # pointed at one bundle file instead of the system store.
    (task_ca_dir / "ca-bundle.crt").write_bytes(
        Path(certifi.where()).read_bytes() + b"\n" + proxy_ca
    )


if __name__ == "__main__":
    main()
