import asyncio
import socket

import pytest
from zeroconf import InterfaceChoice, IPVersion
from zeroconf.asyncio import AsyncServiceInfo, AsyncZeroconf

from lxi_host.discovery import Announcement, Service, identity_entries

# Everything stays inside this computer. Each device has its own loopback address, because answers
# sent to a shared address reach only one of the devices.
CLIENT = ["127.0.0.1"]
ENTRIES = identity_entries("Maker", "Model 1.2", "42", "1.0")
SERVICES = [Service("_lxi._tcp", 8080, ENTRIES), Service("_http._tcp", 8080)]


def announcement(service_name, hostname, number=1, address=None, services=SERVICES, more=()):
    addresses = [address or f"192.0.2.{number}", *more]
    return Announcement(service_name, hostname, addresses, services, [f"127.0.0.{number + 1}"])


async def look_up(service_name, service_type):
    """Ask for a service like a client does. Return None if there is no answer."""
    client = AsyncZeroconf(CLIENT, ip_version=IPVersion.V4Only)
    try:
        info = AsyncServiceInfo(f"{service_type}.local.", f"{service_name}.{service_type}.local.")
        return info if await info.async_request(client.zeroconf, 1500) else None
    finally:
        await client.async_close()


def run(scenario):
    asyncio.run(asyncio.wait_for(scenario, 30))


def test_client_finds_the_services():
    async def scenario():
        device = announcement("Maker Model 1.2 – 42", "lxi-test-a")
        await device.start()
        try:
            lxi, http = await asyncio.gather(
                look_up("Maker Model 1.2 – 42", "_lxi._tcp"),
                look_up("Maker Model 1.2 – 42", "_http._tcp"),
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


def test_names_in_use_get_a_number():
    async def scenario():
        # The first device uses the name for only one of the services
        first = announcement("LXI test B", "lxi-test-b", services=SERVICES[1:])
        second = announcement("LXI test B", "lxi-test-b", 2)
        third = announcement("LXI test B", "lxi-test-b", 3)
        try:
            for device in (first, second, third):
                await device.start()
            assert (first.service_name, first.hostname) == ("LXI test B", "lxi-test-b")
            assert (second.service_name, second.hostname) == ("LXI test B-2", "lxi-test-b-2")
            assert (third.service_name, third.hostname) == ("LXI test B-3", "lxi-test-b-3")
            for service_type in ("_lxi._tcp", "_http._tcp"):
                info = await look_up("LXI test B-2", service_type)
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


def test_hostname_of_the_same_computer_is_no_conflict():
    async def scenario():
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


def test_long_names_are_shortened():
    async def scenario():
        device = announcement("ä" * 40, "lxi-test-e")
        await device.start()
        await device.close()
        assert device.service_name == "ä" * 31

    run(scenario())


def test_start_twice():
    async def scenario():
        device = announcement("LXI test F", "lxi-test-f")
        await device.start()
        try:
            with pytest.raises(RuntimeError):
                await device.start()
        finally:
            await device.close()
        await device.close()

    run(scenario())


def test_long_entries_are_rejected():
    with pytest.raises(ValueError, match="Model"):
        Service("_lxi._tcp", 80, {"Model": "x" * 250})


def test_error_while_announcing(monkeypatch):
    async def fail(self, info):
        raise OSError("No network")

    async def scenario():
        device = announcement("LXI test G", "lxi-test-g")
        with monkeypatch.context() as patch:
            patch.setattr(AsyncZeroconf, "async_register_service", fail)
            with pytest.raises(OSError, match="No network"):
                await device.start()
        # Nothing is left of the failed try
        await device.start()
        await device.close()

    run(scenario())


@pytest.mark.parametrize("hostnames", [("lxi-test-h",) * 2, ("lxi-test-h", "lxi-test-i")])
def test_devices_that_start_at_the_same_moment(hostnames, monkeypatch):
    async def find_nothing(*args):
        pass

    # Two devices only miss each other if they ask within milliseconds
    monkeypatch.setattr("zeroconf.Zeroconf.async_check_service", find_nothing)

    async def scenario():
        first = announcement("LXI test H", hostnames[0])
        second = announcement("LXI test H", hostnames[1], 2)
        try:
            await asyncio.gather(first.start(), second.start())
            # Usually the comparison decides, but one can also be faster to take the hostname
            assert {first.service_name, second.service_name} == {"LXI test H", "LXI test H-2"}
            expected = {"lxi-test-h", "lxi-test-h-2" if len(set(hostnames)) == 1 else "lxi-test-i"}
            assert {first.hostname, second.hostname} == expected
            for device, address in (first, "192.0.2.1"), (second, "192.0.2.2"):
                for service_type in ("_lxi._tcp", "_http._tcp"):
                    info = await look_up(device.service_name, service_type)
                    assert info.server == f"{device.hostname}.local."
                    assert info.parsed_addresses() == [address]
        finally:
            await asyncio.gather(first.close(), second.close())

    run(scenario())


def test_ipv6_addresses():
    async def scenario():
        first = announcement("LXI test J", "lxi-test-j", more=["fe80::1", "2001:db8::1"])
        second = announcement("LXI test K", "lxi-test-j", 2, address="2001:db8::2")
        try:
            await first.start()
            await second.start()
            # Apple devices want IPv6 addresses to be sent over IPv4 too
            info = await look_up("LXI test J", "_lxi._tcp")
            assert set(info.parsed_addresses()) == {"192.0.2.1", "fe80::1", "2001:db8::1"}
            assert second.hostname == "lxi-test-j-2"
        finally:
            await asyncio.gather(first.close(), second.close())

    run(scenario())


@pytest.mark.parametrize(
    ("addresses", "version"),
    [
        (["192.0.2.1"], IPVersion.V4Only),
        (["fe80::1"], IPVersion.V6Only),
        (["192.0.2.1", "fe80::1"], IPVersion.All),
    ],
)
def test_network_protocol_follows_the_addresses(monkeypatch, addresses, version):
    class NetworkUsedError(Exception):
        pass

    def open_sockets(interfaces, ip_version):
        raise NetworkUsedError(interfaces, ip_version)

    monkeypatch.setattr("lxi_host.discovery.AsyncZeroconf", open_sockets)
    device = Announcement("LXI test L", "lxi-test-l", addresses, SERVICES)
    with pytest.raises(NetworkUsedError) as error:
        run(device.start())
    assert error.value.args == (InterfaceChoice.All, version)


def has_ipv6_multicast():
    """Linux usually has no route for this inside of the computer, but Windows has."""
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_DGRAM) as sock:
            sock.bind(("::1", 0))
            sock.sendto(b"", ("ff02::fb", 5353))
    except OSError:
        return False
    return True


@pytest.mark.skipif(not has_ipv6_multicast(), reason="No IPv6 multicast inside this computer")
def test_network_without_ipv4():
    async def scenario():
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
