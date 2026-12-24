import socket
import ssl
from pathlib import Path

import pytest
import trustme


@pytest.fixture(scope="session")
def authority() -> trustme.CA:
    return trustme.CA()


@pytest.fixture(scope="session")
def files(authority: trustme.CA, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    folder = tmp_path_factory.mktemp("certificate")
    certificate = authority.issue_cert("127.0.0.1", "127.0.0.2", "::1")
    certificate.cert_chain_pems[0].write_to_path(folder / "device.crt")
    certificate.private_key_pem.write_to_path(folder / "device.key")
    return folder / "device.crt", folder / "device.key"


@pytest.fixture
def context(authority: trustme.CA) -> ssl.SSLContext:
    context = ssl.create_default_context()
    authority.configure_trust(context)
    return context


@pytest.fixture
def addresses() -> list[str]:
    """Two addresses of this computer. Not all computers have IPv6, and macOS has no 127.0.0.2."""
    try:
        with socket.create_server(("::1", 0), family=socket.AF_INET6):
            return ["127.0.0.1", "::1"]
    except OSError:
        return ["127.0.0.1", "127.0.0.2"]
