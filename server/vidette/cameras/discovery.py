"""Looking for cameras on the home network, when a person presses "Find cameras".

Two cheap looks, both local, nothing leaves the network:

- **ONVIF WS-Discovery**: one multicast question ("which video devices are here?");
  cameras that speak ONVIF answer with their address and a name.
- **A port check** of the machine's own private /24: a TCP connect to the few ports
  cameras listen on (RTSP 554 and 8554; 8000 and 9000 only tell "a camera is here, but
  its RTSP is switched off"). No login is tried and no stream is opened.

Rules:

- only private (RFC 1918) networks are scanned, and never more than 254 addresses;
- an address on the never-touch list is not connected to and its ARP entry is not read;
  when one of them lives on this network the ONVIF question is not asked at all (a
  multicast packet cannot leave anyone out), and the port check finds the cameras. The
  list is `managed_cameras.discovery.exclude`, plus `VIDETTE_DISCOVERY_EXCLUDE`
  (comma-separated), plus one address per line in `~/.config/vidette/discovery-exclude`;
- the maker of a device is a hint from the first half of its network card's address
  (a short built-in table, no lookup service), used only to say "this looks like a
  camera" and which stream address to try first.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import os
import re
import shutil
import socket
import uuid
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlsplit

ENV_EXCLUDE = "VIDETTE_DISCOVERY_EXCLUDE"
EXCLUDE_FILE = Path("~/.config/vidette/discovery-exclude")
RTSP_PORTS = (554, 8554)
HINT_PORTS = (8000, 9000)  # vendor service ports: a camera whose RTSP may be off
MAX_HOSTS = 254
CONNECT_TIMEOUT_S = 0.6
CONCURRENCY = 64
WS_DISCOVERY_ADDR = ("239.255.255.250", 3702)
WS_WAIT_S = 2.0

# First three bytes of a network card's address → who made it (and our vendor id).
# Deliberately short: makers of cameras people actually mount at home.
_OUI: dict[str, tuple[str, str]] = {
    "ec:71:db": ("reolink", "Reolink"),
    "b4:6d:c2": ("reolink", "Reolink"),
    "44:ef:bf": ("reolink", "Reolink"),
    "44:19:b6": ("hikvision", "Hikvision"),
    "c0:56:e3": ("hikvision", "Hikvision"),
    "28:57:be": ("hikvision", "Hikvision"),
    "4c:bd:8f": ("hikvision", "Hikvision"),
    "3c:ef:8c": ("dahua", "Dahua"),
    "90:02:a9": ("dahua", "Dahua"),
    "e0:50:8b": ("dahua", "Dahua"),
    "9c:8e:cd": ("dahua", "Amcrest"),
    "00:40:8c": ("other", "Axis"),
    "ac:cc:8e": ("other", "Axis"),
    "b8:a4:4f": ("other", "Axis"),
}

Connector = Callable[[str, int, float], Awaitable[bool]]


@dataclass
class Found:
    host: str
    ports: list[int] = field(default_factory=list)
    rtsp: bool = False  # an RTSP port answered
    onvif: bool = False
    vendor: str | None = None  # our vendor id (models.VENDORS)
    maker: str | None = None  # for people: "Reolink"
    name: str | None = None  # what the camera calls itself over ONVIF

    @property
    def rtsp_port(self) -> int | None:
        return next((p for p in self.ports if p in RTSP_PORTS), None)


class Excluded:
    """The never-touch list: addresses and networks nothing here may connect to."""

    def __init__(self, items: Iterable[str] = ()) -> None:
        self._networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
        for item in items:
            text = item.strip()
            if not text or text.startswith("#"):
                continue
            with contextlib.suppress(ValueError):
                self._networks.append(ipaddress.ip_network(text, strict=False))

    @classmethod
    def load(
        cls,
        configured: Iterable[str] = (),
        *,
        env: dict[str, str] | None = None,
        file: Path | None = None,
    ) -> Excluded:
        environ = os.environ if env is None else env
        items = list(configured)
        items += environ.get(ENV_EXCLUDE, "").split(",")
        path = (file or EXCLUDE_FILE).expanduser()
        with contextlib.suppress(OSError, UnicodeDecodeError):
            items += path.read_text(encoding="utf-8").splitlines()
        return cls(items)

    def __contains__(self, host: object) -> bool:
        if not isinstance(host, str):
            return False
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            # A name: resolve nothing here. Names are only excluded when they are spelled
            # out, which the list (addresses and networks) cannot do; callers resolve first.
            return False
        return any(address in network for network in self._networks)

    def __len__(self) -> int:
        return len(self._networks)

    def touches(self, network: ipaddress.IPv4Network | None) -> bool:
        """True when something on the list lives in `network`."""
        return network is not None and any(
            isinstance(item, ipaddress.IPv4Network) and item.overlaps(network)
            for item in self._networks
        )


def resolve_excluded(host: str, excluded: Excluded) -> bool:
    """True when `host` (an address, or a name that resolves to one) is on the list."""
    if host in excluded:
        return True
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return False
    if not len(excluded):
        return False
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except OSError:
        return False
    return any(str(info[4][0]) in excluded for info in infos)


def local_address() -> str | None:
    """This machine's address on its main network (no packet is sent: a UDP socket is
    only pointed at a documentation address to ask the routing table)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("192.0.2.1", 9))
        return str(sock.getsockname()[0])
    except OSError:
        return None
    finally:
        sock.close()


def home_network(address: str | None) -> ipaddress.IPv4Network | None:
    """The /24 around a private address; None for anything public or odd."""
    if address is None:
        return None
    try:
        ip = ipaddress.IPv4Address(address)
    except ValueError:
        return None
    if not ip.is_private or ip.is_loopback or ip.is_link_local:
        return None
    return ipaddress.IPv4Network(f"{ip}/24", strict=False)


async def tcp_open(host: str, port: int, timeout: float) -> bool:
    try:
        _reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    except (OSError, TimeoutError):
        return False
    writer.close()
    with contextlib.suppress(OSError, TimeoutError):
        await asyncio.wait_for(writer.wait_closed(), 0.5)
    return True


_PROBE = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope" '
    'xmlns:w="http://schemas.xmlsoap.org/ws/2004/08/addressing" '
    'xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery" '
    'xmlns:dn="http://www.onvif.org/ver10/network/wsdl">'
    "<e:Header><w:MessageID>uuid:{id}</w:MessageID>"
    "<w:To>urn:schemas-xmlsoap-org:ws:2005:04:discovery</w:To>"
    "<w:Action>http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</w:Action></e:Header>"
    "<e:Body><d:Probe><d:Types>dn:NetworkVideoTransmitter</d:Types></d:Probe></e:Body>"
    "</e:Envelope>"
)
_XADDRS_RE = re.compile(r"<[^>]*XAddrs[^>]*>([^<]+)<", re.IGNORECASE)
_SCOPES_RE = re.compile(r"<[^>]*Scopes[^>]*>([^<]+)<", re.IGNORECASE)


def parse_probe_match(text: str) -> tuple[list[str], str | None]:
    """(hosts, name) from one WS-Discovery answer; lenient, never raises."""
    hosts: list[str] = []
    for match in _XADDRS_RE.finditer(text):
        for address in match.group(1).split():
            with contextlib.suppress(ValueError):
                host = urlsplit(address).hostname
                if host and host not in hosts:
                    hosts.append(host)
    name: str | None = None
    for match in _SCOPES_RE.finditer(text):
        scopes = match.group(1).split()
        for kind in ("name", "hardware"):
            found = next((s for s in scopes if f"/{kind}/" in s), None)
            if found:
                name = unquote(found.rsplit("/", 1)[-1]).strip() or None
                break
        if name:
            break
    return hosts, name


async def ws_discovery(wait_s: float = WS_WAIT_S, bind: str | None = None) -> dict[str, str | None]:
    """host → name for every ONVIF device that answered one multicast question."""
    loop = asyncio.get_running_loop()
    answers: dict[str, str | None] = {}

    class _Protocol(asyncio.DatagramProtocol):
        def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
            hosts, name = parse_probe_match(data.decode("utf-8", errors="replace"))
            # the address the answer came from is the one certainly reachable from here
            for host in [addr[0], *hosts][:1]:
                answers.setdefault(host, name)

    try:
        transport, _ = await loop.create_datagram_endpoint(
            _Protocol, local_addr=(bind or "0.0.0.0", 0), family=socket.AF_INET
        )
    except OSError:
        return answers
    try:
        message = _PROBE.format(id=uuid.uuid4()).encode()
        for _ in range(2):  # UDP: ask twice
            with contextlib.suppress(OSError):
                transport.sendto(message, WS_DISCOVERY_ADDR)
            await asyncio.sleep(wait_s / 2)
    finally:
        transport.close()
    return answers


_MAC_RE = re.compile(
    r"\(?(\d+\.\d+\.\d+\.\d+)\)?\s+(?:at\s+)?(?:\S+\s+)*?"
    r"((?:[0-9a-f]{1,2}:){5}[0-9a-f]{1,2})",
    re.I,
)


def parse_arp(text: str) -> dict[str, str]:
    """host → network card address from `arp -an` (macOS, Linux) or /proc/net/arp."""
    table: dict[str, str] = {}
    for line in text.splitlines():
        match = _MAC_RE.search(line)
        if match is None:
            continue
        mac = ":".join(part.zfill(2) for part in match.group(2).lower().split(":"))
        if mac != "00:00:00:00:00:00" and mac != "ff:ff:ff:ff:ff:ff":
            table[match.group(1)] = mac
    return table


async def arp_table() -> dict[str, str]:
    proc_arp = Path("/proc/net/arp")
    if proc_arp.is_file():
        with contextlib.suppress(OSError):
            return parse_arp(proc_arp.read_text(encoding="utf-8"))
    arp = shutil.which("arp")
    if arp is None:
        return {}
    try:
        proc = await asyncio.create_subprocess_exec(
            arp, "-an",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )  # fmt: skip
        stdout, _ = await asyncio.wait_for(proc.communicate(), 5)
    except (OSError, TimeoutError):
        return {}
    return parse_arp(stdout.decode("utf-8", errors="replace"))


def maker_of(mac: str | None) -> tuple[str, str] | None:
    return None if mac is None else _OUI.get(mac[:8])


async def discover(
    *,
    excluded: Excluded,
    hosts: Iterable[str] | None = None,
    connector: Connector = tcp_open,
    onvif: Callable[[], Awaitable[dict[str, str | None]]] | None = ws_discovery,
    arp: Callable[[], Awaitable[dict[str, str]]] | None = arp_table,
    skip: Iterable[str] = (),
) -> list[Found]:
    """Devices on the home network that look like cameras, the readiest first.

    `hosts`: the addresses to check (default: this machine's private /24). `skip`:
    addresses already known (cameras added before), left alone. Everything on `excluded`
    is left alone at every step."""
    own = local_address()
    network = home_network(own)
    if hosts is None:
        hosts = [] if network is None else [str(ip) for ip in network.hosts()]
    # a multicast question reaches every device, the never-touch ones too: it is only
    # asked when none of them lives on this network
    if excluded.touches(network):
        onvif = None
    left_alone = {own, *skip}
    targets = [h for h in hosts if h not in left_alone and h not in excluded][:MAX_HOSTS]

    found: dict[str, Found] = {}
    if onvif is not None:
        for host, name in (await onvif()).items():
            if host in left_alone or host in excluded:
                continue
            found[host] = Found(host=host, onvif=True, name=name)

    gate = asyncio.Semaphore(CONCURRENCY)

    async def check(host: str) -> None:
        async with gate:
            open_ports = [
                port
                for port in (*RTSP_PORTS, *HINT_PORTS)
                if await connector(host, port, CONNECT_TIMEOUT_S)
            ]
        if open_ports:
            entry = found.setdefault(host, Found(host=host))
            entry.ports = open_ports
            entry.rtsp = any(port in RTSP_PORTS for port in open_ports)

    await asyncio.gather(*(check(host) for host in {*targets, *found}))

    table = await arp() if arp is not None else {}
    result: list[Found] = []
    for entry in found.values():
        maker = maker_of(table.get(entry.host))
        if maker is not None:
            entry.vendor, entry.maker = maker
        # a vendor service port alone says little: keep it only for a known camera maker
        if not entry.rtsp and not entry.onvif and maker is None:
            continue
        result.append(entry)
    result.sort(
        key=lambda f: (not f.rtsp, not (f.onvif or f.maker), ipaddress.ip_address(f.host))
    )
    return result
