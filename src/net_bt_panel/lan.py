"""Local IP discovery and unprivileged LAN host scanner."""

from __future__ import annotations

import ipaddress
import json
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from .utils import run_cmd


@dataclass
class LocalInterface:
    ifname: str
    operstate: str
    mac: str = ""
    ipv4_cidrs: list[str] = field(default_factory=list)
    ipv6_addrs: list[str] = field(default_factory=list)
    gateway: str = ""

    @property
    def primary_ipv4(self) -> str:
        return self.ipv4_cidrs[0].split("/", 1)[0] if self.ipv4_cidrs else ""


@dataclass
class LanHost:
    ip: str
    hostname: str = ""
    mac: str = ""
    vendor: str = ""
    state: str = "up"
    iface: str = ""
    is_self: bool = False
    is_gateway: bool = False
    latency_ms: float | None = None


def get_default_gateways() -> dict[str, str]:
    """Return mapping of interface -> default IPv4 gateway."""
    rc, out, _ = run_cmd(["ip", "-j", "route", "show", "default"], timeout=5.0)
    gateways: dict[str, str] = {}
    if rc != 0 or not out.strip():
        return gateways
    try:
        routes = json.loads(out)
    except json.JSONDecodeError:
        return gateways
    for route in routes:
        dev = route.get("dev")
        gw = route.get("gateway")
        if dev and gw and dev not in gateways:
            gateways[str(dev)] = str(gw)
    return gateways


def get_local_interfaces(include_down: bool = False) -> list[LocalInterface]:
    """Read local non-loopback network interfaces and their IPs."""
    rc, out, _ = run_cmd(["ip", "-j", "addr", "show"], timeout=5.0)
    if rc != 0 or not out.strip():
        return []
    try:
        raw_ifaces = json.loads(out)
    except json.JSONDecodeError:
        return []

    gateways = get_default_gateways()
    result: list[LocalInterface] = []

    for item in raw_ifaces:
        ifname = str(item.get("ifname", ""))
        if not ifname or ifname == "lo":
            continue
        operstate = str(item.get("operstate", "UNKNOWN"))
        mac = str(item.get("address", "")).upper()
        ipv4_cidrs: list[str] = []
        ipv6_addrs: list[str] = []

        for addr_info in item.get("addr_info", []):
            family = addr_info.get("family")
            local = addr_info.get("local")
            prefix = addr_info.get("prefixlen")
            scope = addr_info.get("scope", "")
            if not local:
                continue
            if family == "inet":
                ipv4_cidrs.append(f"{local}/{prefix}")
            elif family == "inet6" and scope != "link":
                ipv6_addrs.append(f"{local}/{prefix}")

        if not include_down and not ipv4_cidrs and not ipv6_addrs and operstate != "UP":
            continue

        result.append(
            LocalInterface(
                ifname=ifname,
                operstate=operstate,
                mac=mac,
                ipv4_cidrs=ipv4_cidrs,
                ipv6_addrs=ipv6_addrs,
                gateway=gateways.get(ifname, ""),
            )
        )

    # Prefer interfaces with IPv4 / default gateway first.
    result.sort(
        key=lambda x: (
            0 if x.gateway else 1,
            0 if x.ipv4_cidrs else 1,
            x.ifname,
        )
    )
    return result


def get_scannable_subnets(ifaces: list[LocalInterface] | None = None) -> list[tuple[str, str]]:
    """Return list of (ifname, network_cidr) suitable for fast LAN discovery."""
    ifaces = ifaces if ifaces is not None else get_local_interfaces()
    subnets: list[tuple[str, str]] = []
    seen: set[str] = set()
    skip_prefixes = ("tun", "tap", "tailscale", "wg", "docker", "veth", "virbr")

    for iface in ifaces:
        if iface.ifname.startswith(skip_prefixes):
            continue
        for cidr in iface.ipv4_cidrs:
            try:
                net = ipaddress.IPv4Interface(cidr).network
            except ValueError:
                continue
            if net.prefixlen < 22:
                # Cap overly broad subnets to the local /24 so discovery completes quickly.
                ip_part = cidr.split("/", 1)[0]
                net = ipaddress.IPv4Network(f"{ip_part}/24", strict=False)
            if net.prefixlen >= 31:
                continue
            net_str = str(net)
            if net_str not in seen:
                seen.add(net_str)
                subnets.append((iface.ifname, net_str))
    return subnets


def _read_ip_neighbors() -> dict[str, tuple[str, str, str]]:
    """Return mapping of ip -> (mac, state, dev) from kernel ARP/NDP cache."""
    rc, out, _ = run_cmd(["ip", "-j", "neigh", "show"], timeout=5.0)
    neighbors: dict[str, tuple[str, str, str]] = {}
    if rc != 0 or not out.strip():
        return neighbors
    try:
        items = json.loads(out)
    except json.JSONDecodeError:
        return neighbors

    for item in items:
        dst = str(item.get("dst", "")).strip()
        lladdr = str(item.get("lladdr", "")).upper().strip()
        dev = str(item.get("dev", "")).strip()
        states = item.get("state", [])
        state = str(states[0]) if states else ""
        if dst and (lladdr or state):
            if ":" in dst:  # Keep IPv4 clean for ARP table enrichment
                continue
            neighbors[dst] = (lladdr, state, dev)
    return neighbors


def _parse_nmap_xml(xml_text: str) -> dict[str, LanHost]:
    hosts: dict[str, LanHost] = {}
    if not xml_text.strip():
        return hosts
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return hosts

    for host_el in root.findall("host"):
        status_el = host_el.find("status")
        state = status_el.get("state", "up") if status_el is not None else "up"
        if state != "up":
            continue

        ip = ""
        mac = ""
        vendor = ""
        for addr_el in host_el.findall("address"):
            atype = addr_el.get("addrtype", "")
            if atype == "ipv4":
                ip = addr_el.get("addr", "")
            elif atype == "mac":
                mac = addr_el.get("addr", "").upper()
                vendor = addr_el.get("vendor", "")

        if not ip:
            continue

        hostname = ""
        hostnames_el = host_el.find("hostnames")
        if hostnames_el is not None:
            hn_el = hostnames_el.find("hostname")
            if hn_el is not None:
                hostname = hn_el.get("name", "")

        latency_ms: float | None = None
        times_el = host_el.find("times")
        if times_el is not None and times_el.get("srtt"):
            try:
                latency_ms = round(int(times_el.get("srtt", "0")) / 1000.0, 1)
            except ValueError:
                latency_ms = None

        hosts[ip] = LanHost(
            ip=ip,
            hostname=hostname,
            mac=mac,
            vendor=vendor,
            state="up",
            latency_ms=latency_ms,
        )
    return hosts


def scan_lan_hosts(target_cidr: str | None = None) -> tuple[list[LanHost], list[str], str]:
    """Scan active LAN subnets via unprivileged nmap -sn + ip neigh cache.

    Returns (hosts, scanned_cidrs, error_message).
    """
    ifaces = get_local_interfaces()
    self_ips: dict[str, LocalInterface] = {}
    gw_ips: set[str] = set()
    for iface in ifaces:
        for cidr in iface.ipv4_cidrs:
            self_ips[cidr.split("/", 1)[0]] = iface
        if iface.gateway:
            gw_ips.add(iface.gateway)

    if target_cidr:
        subnets = [("", target_cidr)]
    else:
        subnets = get_scannable_subnets(ifaces)

    if not subnets:
        return [], [], "No active IPv4 LAN subnet detected."

    hosts: dict[str, LanHost] = {}
    scanned: list[str] = []
    errors: list[str] = []

    for ifname, cidr in subnets:
        scanned.append(cidr)
        rc, out, err = run_cmd(
            [
                "nmap",
                "-sn",
                "--max-retries",
                "1",
                "--host-timeout",
                "600ms",
                "-oX",
                "-",
                cidr,
            ],
            timeout=25.0,
        )
        if rc == 0:
            parsed = _parse_nmap_xml(out)
            for ip, host in parsed.items():
                if not host.iface:
                    host.iface = ifname
                hosts[ip] = host
        elif err:
            errors.append(err)

    # Enrich with kernel ARP table (populated by nmap probes).
    neighbors = _read_ip_neighbors()
    networks = []
    for _ifn, cidr in subnets:
        try:
            networks.append(ipaddress.IPv4Network(cidr, strict=False))
        except ValueError:
            pass

    for ip, (mac, state, dev) in neighbors.items():
        if state in ("FAILED", "INCOMPLETE"):
            continue
        try:
            ip_obj = ipaddress.IPv4Address(ip)
        except ValueError:
            continue
        if not any(ip_obj in net for net in networks):
            continue
        if ip in hosts:
            if not hosts[ip].mac and mac:
                hosts[ip].mac = mac
            if not hosts[ip].iface and dev:
                hosts[ip].iface = dev
        else:
            hosts[ip] = LanHost(
                ip=ip,
                mac=mac,
                state=state.lower() if state else "neigh",
                iface=dev,
            )

    # Ensure our own local IPs appear cleanly with MAC & interface.
    for ip, iface in self_ips.items():
        if ip in hosts:
            hosts[ip].is_self = True
            hosts[ip].iface = iface.ifname
            if not hosts[ip].mac:
                hosts[ip].mac = iface.mac
        elif any(ipaddress.IPv4Address(ip) in net for net in networks):
            hosts[ip] = LanHost(
                ip=ip,
                hostname="this-device",
                mac=iface.mac,
                state="self",
                iface=iface.ifname,
                is_self=True,
            )

    for ip, host in hosts.items():
        if ip in gw_ips:
            host.is_gateway = True

    sorted_hosts = sorted(hosts.values(), key=lambda h: ipaddress.IPv4Address(h.ip))
    return sorted_hosts, scanned, "; ".join(errors)
