import asyncio
import ssl

import pytest

from lxi_host._tls import create_ssl_context


@pytest.mark.parametrize("has_setting", [True, False])
def test_ciphers(files, monkeypatch, has_setting):
    """Only what NIST SP 800-52 and BSI TR-02102-2 list, as far as Python can restrict it."""
    calls = []
    if has_setting:
        # Python 3.15 has this
        monkeypatch.setattr(
            ssl.SSLContext, "set_ciphersuites", lambda _, names: calls.append(names), raising=False
        )
    else:
        monkeypatch.setattr(ssl.SSLContext, "set_ciphersuites", None, raising=False)
    context = create_ssl_context(*files)
    names = {c["name"] for c in context.get_ciphers() if c["protocol"] == "TLSv1.2"}
    assert names == {
        f"ECDHE-{key}-AES{size}-GCM-SHA{hash_size}"
        for key in ("ECDSA", "RSA")
        for size, hash_size in ((128, 256), (256, 384))
    }
    assert calls == ["TLS_AES_256_GCM_SHA384:TLS_AES_128_GCM_SHA256"] * has_setting


@pytest.mark.parametrize(
    ("version", "ciphers", "is_accepted"),
    [
        ("TLSv1_3", "DEFAULT", True),
        ("TLSv1_2", "ECDHE+AESGCM", True),
        ("TLSv1_2", "ECDHE+CHACHA20", False),
        ("TLSv1_2", "ECDHE+AES256+SHA384:!AESGCM", False),
    ],
)
def test_handshake(authority, files, version, ciphers, is_accepted):
    client = ssl.create_default_context()
    authority.configure_trust(client)
    client.maximum_version = ssl.TLSVersion[version]
    client.set_ciphers(ciphers)
    check_connection(files, client, is_accepted)


@pytest.mark.parametrize("version", ["TLSv1_2", "TLSv1_3"])
@pytest.mark.parametrize(("curve", "is_accepted"), [("prime256v1", True), ("X25519", False)])
def test_key_exchange(authority, files, version, curve, is_accepted):
    """BSI TR-02102-2 does not list X25519."""
    client = ssl.create_default_context()
    authority.configure_trust(client)
    client.maximum_version = ssl.TLSVersion[version]
    client.set_ecdh_curve(curve)
    check_connection(files, client, is_accepted)


def test_renegotiation(files):
    assert create_ssl_context(*files).options & ssl.OP_NO_RENEGOTIATION


def check_connection(files, client, is_accepted):
    async def main():
        server = await asyncio.start_server(
            lambda _, writer: writer.close(), "127.0.0.1", 0, ssl=create_ssl_context(*files)
        )
        async with server:
            port = server.sockets[0].getsockname()[1]
            _, writer = await asyncio.open_connection("127.0.0.1", port, ssl=client)
            writer.close()

    if is_accepted:
        asyncio.run(main())
    else:
        with pytest.raises(OSError):
            asyncio.run(main())
