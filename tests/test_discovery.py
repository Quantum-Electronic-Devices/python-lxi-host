import asyncio
import logging
import sys
from collections.abc import Awaitable, Coroutine, Sequence
from types import SimpleNamespace
from typing import Never, override

import ifaddr
import pytest
from zeroconf import InterfaceChoice, IPVersion, ServiceInfo, Zeroconf
from zeroconf._protocol.outgoing import DNSOutgoing
from zeroconf._transport import _WrappedTransport
from zeroconf.asyncio import AsyncServiceInfo, AsyncZeroconf

from lxi_host.discovery import Announcement, Service, _LocalFilter, identity_entries

# Everything stays inside this computer. Each device has its own loopback address, because answers
# sent to a shared address reach only one of the devices.
CLIENT = ["127.0.0.1"]
ENTRIES = identity_entries("Maker", "Model 1.2", "42", "1.0")
SERVICES = [Service("_lxi._tcp", 8080, ENTRIES), Service("_http._tcp", 8080)]


def announcement(
    service_name: str,
    hostname: str,
    number: int = 1,
    address: str | None = None,
    services: list[Service] = SERVICES,
    more: Sequence[str] = (),
) -> Announcement:
    addresses = [address or f"192.0.2.{number}", *more]
    return Announcement(service_name, hostname, addresses, services, [f"127.0.0.{number + 1}"])


async def look_up(service_name: str, service_type: str) -> ServiceInfo | None:
    """Ask for a service like a client does. Return None if there is no answer."""
    client = AsyncZeroconf(CLIENT, ip_version=IPVersion.V4Only)
    try:
        info = AsyncServiceInfo(f"{service_type}.local.", f"{service_name}.{service_type}.local.")
        return info if await info.async_request(client.zeroconf, 1500) else None
    finally:
        await client.async_close()


async def find(service_name: str, service_type: str) -> ServiceInfo:
    info = await look_up(service_name, service_type)
    assert info is not None
    return info


def run(scenario: Coroutine[object, object, None]) -> None:
    asyncio.run(asyncio.wait_for(scenario, 30))


def test_client_finds_the_services() -> None:
    async def scenario() -> None:
        device = announcement("Maker Model 1.2 – 42", "lxi-test-a")
        await device.start()
        try:
            lxi, http = await asyncio.gather(
                find("Maker Model 1.2 – 42", "_lxi._tcp"),
                find("Maker Model 1.2 – 42", "_http._tcp"),
            )
        finally:
            await device.close()
        assert lxi.port == http.port == 8080
        assert lxi.server == "lxi-test-a.local."
        assert lxi.parsed_addresses() == ["192.0.2.1"]
        assert lxi.decoded_properties == ENTRIES
        assert list(lxi.properties)[0] == b"txtvers"
        assert not http.decoded_properties
        assert await look_up("Maker Model 1.2 – 42", "_lxi._tcp") is None

    run(scenario())


def test_names_in_use_get_a_number() -> None:
    async def scenario() -> None:
        # The first device uses the name for only one of the services
        first = announcement("LXI test B", "lxi-test-b", services=SERVICES[1:])
        second = announcement("LXI test B", "lxi-test-b", 2)
        third = announcement("LXI test B", "lxi-test-b", 3)
        try:
            for device in (first, second, third):
                await device.start()
            assert (first.service_name, first.hostname) == ("LXI test B", "lxi-test-b")
            assert (second.service_name, second.hostname) == ("LXI test B (2)", "lxi-test-b-2")
            assert (third.service_name, third.hostname) == ("LXI test B (3)", "lxi-test-b-3")
            for service_type in ("_lxi._tcp", "_http._tcp"):
                info = await find("LXI test B (2)", service_type)
                assert info.parsed_addresses() == ["192.0.2.2"]
            # The failed try with the first name leaves nothing behind
            assert await look_up("LXI test B", "_lxi._tcp") is None

            await first.close()
            await second.close()
            await second.start()
            assert (second.service_name, second.hostname) == ("LXI test B", "lxi-test-b")
        finally:
            for device in (first, second, third):
                await device.close()

    run(scenario())


def test_hostname_of_the_same_computer_is_no_conflict() -> None:
    async def scenario() -> None:
        first = announcement("LXI test C", "lxi-test-c")
        second = announcement("LXI test D", "lxi-test-c", 2, address="192.0.2.1")
        try:
            await first.start()
            await second.start()
            assert second.hostname == "lxi-test-c"
        finally:
            await first.close()
            await second.close()

    run(scenario())


def test_long_names_are_shortened() -> None:
    async def scenario() -> None:
        device = announcement("ä" * 40, "lxi-test-e")
        await device.start()
        await device.close()
        assert device.service_name == "ä" * 31

    run(scenario())


def test_start_twice() -> None:
    async def scenario() -> None:
        device = announcement("LXI test F", "lxi-test-f")
        await device.start()
        try:
            with pytest.raises(RuntimeError):
                await device.start()
        finally:
            await device.close()
        await device.close()

    run(scenario())


def test_long_entries_are_rejected() -> None:
    with pytest.raises(ValueError, match="Model"):
        Service("_lxi._tcp", 80, {"Model": "x" * 250})


def test_error_while_announcing(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fail(*_: object) -> Never:
        raise OSError("No network")

    async def scenario() -> None:
        device = announcement("LXI test G", "lxi-test-g")
        with monkeypatch.context() as patch:
            patch.setattr(AsyncZeroconf, "async_register_service", fail)
            with pytest.raises(OSError, match="No network"):
                await device.start()
        # Nothing is left of the failed try
        await device.start()
        await device.close()

    run(scenario())


@pytest.mark.parametrize("delay", [0, 0.3])
@pytest.mark.parametrize("hostnames", [("lxi-test-h",) * 2, ("lxi-test-h", "lxi-test-i")])
def test_devices_that_start_at_the_same_moment(
    hostnames: tuple[str, str], delay: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def find_nothing(*_: object) -> None:
        pass

    # Two devices only miss each other if they ask within milliseconds
    monkeypatch.setattr("zeroconf.Zeroconf.async_check_service", find_nothing)

    async def scenario() -> None:
        first = announcement("LXI test H", hostnames[0])
        second = announcement("LXI test H", hostnames[1], 2)

        async def start_later() -> None:
            await asyncio.sleep(delay)
            await first.start()

        try:
            await asyncio.gather(start_later(), second.start())
            # Usually the comparison decides, but one can also be faster to take the hostname
            assert {first.service_name, second.service_name} == {"LXI test H", "LXI test H (2)"}
            expected = {"lxi-test-h", "lxi-test-h-2" if len(set(hostnames)) == 1 else "lxi-test-i"}
            assert {first.hostname, second.hostname} == expected
            for device, address in (first, "192.0.2.1"), (second, "192.0.2.2"):
                for service_type in ("_lxi._tcp", "_http._tcp"):
                    info = await find(device.service_name, service_type)
                    assert info.server == f"{device.hostname}.local."
                    assert info.parsed_addresses() == [address]
        finally:
            await asyncio.gather(first.close(), second.close())

    run(scenario())


async def start_careless_device(service_name: str, hostname: str) -> AsyncZeroconf:
    """Announce a service without a look at the names that are in use, and never give them up."""
    zeroconf = AsyncZeroconf(["127.0.0.9"], ip_version=IPVersion.V4Only)
    info = ServiceInfo(
        "_http._tcp.local.",
        f"{service_name}._http._tcp.local.",
        port=80,
        server=f"{hostname}.local.",
        addresses=[bytes([192, 0, 2, 9])],
    )
    await (await zeroconf.async_register_service(info, cooperating_responders=True))
    return zeroconf


class NextMessage(logging.Handler):
    """Waits until the library logs something."""

    def __init__(self) -> None:
        super().__init__()
        self._is_logged = asyncio.Event()

    async def __aenter__(self) -> None:
        logging.getLogger("lxi_host").addHandler(self)

    async def __aexit__(self, *_: None) -> None:
        await self._is_logged.wait()
        logging.getLogger("lxi_host").removeHandler(self)

    @override
    def emit(self, record: logging.LogRecord) -> None:
        self._is_logged.set()


@pytest.mark.parametrize(
    ("names", "hostname"),
    [
        (("LXI test N", "lxi-test-n"), "lxi-test-n-2"),
        (("LXI test N", "lxi-test-other"), "lxi-test-n"),
        (("LXI test other", "lxi-test-n"), "lxi-test-n-2"),
    ],
)
def test_another_device_takes_the_names_later(
    names: tuple[str, str], hostname: str, caplog: pytest.LogCaptureFixture
) -> None:
    async def scenario() -> None:
        device = announcement("LXI test N", "lxi-test-n")
        await device.start()
        async with NextMessage():
            other = await start_careless_device(*names)
        try:
            assert (device.service_name, device.hostname) == ("LXI test N (2)", hostname)
            for service_type in ("_lxi._tcp", "_http._tcp"):
                info = await find("LXI test N (2)", service_type)
                assert info.server == f"{hostname}.local."
                assert info.parsed_addresses() == ["192.0.2.1"]
            # Nothing is left of the old name, except for the other device
            assert await look_up("LXI test N", "_lxi._tcp") is None
            info = await find(names[0], "_http._tcp")
            assert info.parsed_addresses() == ["192.0.2.9"]
        finally:
            await other.async_unregister_all_services()
            await other.async_close()
            await device.close()

    run(scenario())
    assert "Another device uses the names 'LXI test N' and 'lxi-test-n'" in caplog.text


class Names:
    """Stores the names of a device."""

    def __init__(self, service_name: str, hostname: str) -> None:
        self.names = service_name, hostname
        self.is_saved = asyncio.Event()

    def device(self) -> Announcement:
        return Announcement(
            *self.names, ["192.0.2.1"], SERVICES, ["127.0.0.2"], save_names=self.save
        )

    async def save(self, service_name: str, hostname: str) -> None:
        self.names = service_name, hostname
        self.is_saved.set()


def test_changed_names_are_saved() -> None:
    async def scenario() -> None:
        stored = Names("LXI test U", "lxi-test-u")
        device = stored.device()
        await device.start()
        assert not stored.is_saved.is_set()
        other = await start_careless_device(*stored.names)
        try:
            await stored.is_saved.wait()
            assert stored.names == ("LXI test U (2)", "lxi-test-u-2")
            await device.close()
            # The next number follows, instead of a second one
            second = await start_careless_device(stored.names[0], "lxi-test-other")
            try:
                device = stored.device()
                await device.start()
                assert stored.names == ("LXI test U (3)", "lxi-test-u-2")
            finally:
                await second.async_close()
        finally:
            await other.async_close()
            await device.close()

    run(scenario())


def test_error_while_saving_the_names(caplog: pytest.LogCaptureFixture) -> None:
    async def fail(service_name: str, hostname: str) -> Never:
        raise OSError("Disk full")

    async def scenario() -> None:
        first = announcement("LXI test V", "lxi-test-v")
        second = Announcement(
            "LXI test V", "lxi-test-v", ["192.0.2.2"], SERVICES, ["127.0.0.3"], save_names=fail
        )
        try:
            await first.start()
            await second.start()
            assert await look_up("LXI test V (2)", "_lxi._tcp")
        finally:
            await asyncio.gather(first.close(), second.close())

    run(scenario())
    assert "The new names could not be saved" in caplog.text


def test_error_while_changing_the_names(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def scenario() -> None:
        device = announcement("LXI test P", "lxi-test-p")
        await device.start()
        register = AsyncZeroconf.async_register_service
        calls: list[ServiceInfo] = []

        async def fail_once(
            self: AsyncZeroconf, info: ServiceInfo, **options: bool
        ) -> Awaitable[None]:
            if not options and not calls:
                calls.append(info)
                raise OSError("No network")
            return await register(self, info, **options)

        monkeypatch.setattr(AsyncZeroconf, "async_register_service", fail_once)
        async with NextMessage():
            other = await start_careless_device("LXI test P", "lxi-test-p")
        await other.async_close()
        await device.close()

    run(scenario())
    assert "could not change its names" in caplog.text


def test_ipv6_addresses() -> None:
    async def scenario() -> None:
        first = announcement("LXI test J", "lxi-test-j", more=["fe80::1", "2001:db8::1"])
        second = announcement("LXI test K", "lxi-test-j", 2, address="2001:db8::2")
        try:
            await first.start()
            await second.start()
            # Apple devices want IPv6 addresses to be sent over IPv4 too
            info = await find("LXI test J", "_lxi._tcp")
            assert set(info.parsed_addresses()) == {"192.0.2.1", "fe80::1", "2001:db8::1"}
            assert second.hostname == "lxi-test-j-2"
        finally:
            await asyncio.gather(first.close(), second.close())

    run(scenario())


def test_direct_answers_do_not_have_to_arrive(monkeypatch: pytest.MonkeyPatch) -> None:
    def send_to_everyone(
        self: Zeroconf,
        out: DNSOutgoing,
        addr: str | None = None,
        port: int = 5353,
        v6_flow_scope: tuple[()] | tuple[int, int] = (),
        transport: _WrappedTransport | None = None,
    ) -> None:
        if addr is None:
            send(self, out, addr, port, v6_flow_scope, transport)
        else:
            astray.append(addr)

    # On a computer with several mDNS programs, a direct answer can end up at another one
    astray: list[str] = []
    send = Zeroconf.async_send
    monkeypatch.setattr(Zeroconf, "async_send", send_to_everyone)

    async def scenario() -> None:
        first = announcement("LXI test S", "lxi-test-s")
        second = announcement("LXI test T", "lxi-test-s", 2)
        try:
            await first.start()
            await second.start()
            assert astray
            assert (first.hostname, second.hostname) == ("lxi-test-s", "lxi-test-s-2")
        finally:
            await asyncio.gather(first.close(), second.close())

    run(scenario())


def test_lost_answer_does_not_free_the_hostname(monkeypatch: pytest.MonkeyPatch) -> None:
    class LossyFilter(_LocalFilter):
        @override
        def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
            is_answer = data[2] & 0x80
            if is_answer and not lost:
                lost.append(data)
            else:
                super().datagram_received(data, addr)

    lost: list[bytes] = []
    monkeypatch.setattr("lxi_host.discovery._LocalFilter", LossyFilter)

    async def scenario() -> None:
        first = announcement("LXI test Q", "lxi-test-q")
        second = Announcement(
            "LXI test R",
            "lxi-test-q",
            ["192.0.2.2"],
            SERVICES,
            ["127.0.0.3"],
            only_local_clients=True,
        )
        try:
            await first.start()
            await second.start()
            assert lost
            assert (first.hostname, second.hostname) == ("lxi-test-q", "lxi-test-q-2")
        finally:
            await asyncio.gather(first.close(), second.close())

    run(scenario())


@pytest.mark.parametrize(
    ("platform", "addresses", "version"),
    [
        ("linux", ["192.0.2.1"], IPVersion.V4Only),
        ("linux", ["fe80::1"], IPVersion.V6Only),
        ("linux", ["192.0.2.1", "fe80::1"], IPVersion.All),
        ("darwin", ["fe80::1"], IPVersion.V6Only),
        ("darwin", ["192.0.2.1", "fe80::1"], IPVersion.V4Only),
    ],
)
def test_network_protocol_follows_the_addresses(
    monkeypatch: pytest.MonkeyPatch, platform: str, addresses: list[str], version: IPVersion
) -> None:
    class NetworkUsedError(Exception):
        pass

    def open_sockets(interfaces: InterfaceChoice, ip_version: IPVersion) -> Never:
        raise NetworkUsedError(interfaces, ip_version)

    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr("lxi_host.discovery.AsyncZeroconf", open_sockets)
    device = Announcement("LXI test L", "lxi-test-l", addresses, SERVICES)
    with pytest.raises(NetworkUsedError) as error:
        run(device.start())
    assert error.value.args == (InterfaceChoice.All, version)


@pytest.mark.skipif(sys.platform != "win32", reason="Linux has no IPv6 multicast on ::1")
def test_network_without_ipv4() -> None:
    async def scenario() -> None:
        device = Announcement("LXI test M", "lxi-test-m", ["2001:db8::1"], SERVICES, ["::1"])
        await device.start()
        client = AsyncZeroconf(["::1"], ip_version=IPVersion.V6Only)
        try:
            info = AsyncServiceInfo("_lxi._tcp.local.", "LXI test M._lxi._tcp.local.")
            assert await info.async_request(client.zeroconf, 3000)
            assert info.parsed_addresses() == ["2001:db8::1"]
        finally:
            await client.async_close()
            await device.close()

    run(scenario())


def use_subnets(
    monkeypatch: pytest.MonkeyPatch, *subnets: tuple[str | tuple[str, int, int], int]
) -> None:
    ips = [SimpleNamespace(ip=ip, network_prefix=prefix) for ip, prefix in subnets]
    monkeypatch.setattr(ifaddr, "get_adapters", lambda: [SimpleNamespace(ips=ips)])


@pytest.mark.parametrize("is_local", [True, False])
def test_only_local_clients(monkeypatch: pytest.MonkeyPatch, is_local: bool) -> None:
    if not is_local:
        use_subnets(monkeypatch, ("192.0.2.1", 24))

    async def scenario() -> None:
        device = Announcement(
            "LXI test L",
            "lxi-test-l",
            ["192.0.2.1"],
            SERVICES,
            ["127.0.0.2"],
            only_local_clients=True,
        )
        await device.start()
        try:
            assert (await look_up("LXI test L", "_lxi._tcp") is not None) is is_local
        finally:
            await device.close()

    run(scenario())


def test_filter_for_local_clients(monkeypatch: pytest.MonkeyPatch) -> None:
    use_subnets(
        monkeypatch, ("192.0.2.1", 24), (("2001:db8::1", 0, 0), 64), (("fe80::1", 0, 2), 64)
    )
    calls: list[str | Exception | None] = []

    class Protocol(asyncio.DatagramProtocol):
        @override
        def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
            calls.append(addr[0])

        @override
        def error_received(self, exc: Exception) -> None:
            calls.append(exc)

        @override
        def connection_lost(self, exc: Exception | None) -> None:
            calls.append(exc)

    local = ["192.0.2.9", "::ffff:192.0.2.9", "2001:db8::9", "fe80::9%2"]
    remote = ["198.51.100.1", "::ffff:198.51.100.1", "2001:db8:1::9"]
    protocol = _LocalFilter(Protocol())
    for address in local + remote:
        protocol.datagram_received(b"", (address, 5353))
    error = OSError()
    protocol.error_received(error)
    protocol.connection_lost(None)
    assert calls == [*local, error, None]
