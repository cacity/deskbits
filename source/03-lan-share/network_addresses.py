"""Discover LAN adapters without following a VPN's default route."""
from __future__ import annotations

import ctypes as ct
import ipaddress
import os
import socket


BENCHMARK_NET = ipaddress.ip_network("198.18.0.0/15")
VIRTUAL_NAMES = ("virtual", "vethernet", "hyper-v", "vmware", "vbox", "mihomo", "clash",
                 "wintun", "wireguard", "tailscale", "zerotier", "tap-", "tunnel", "vpn",
                 "loopback", "bluetooth", "蓝牙", "wsl", "docker")


def usable_ipv4(value):
    try:
        address = ipaddress.IPv4Address(value)
    except (ValueError, TypeError):
        return False
    return not (address.is_loopback or address.is_link_local or address.is_unspecified or
                address.is_multicast or address.is_reserved or address in BENCHMARK_NET)


def select_lan_addresses(adapters):
    """Only connected Ethernet/Wi-Fi; gateway and interface metric break ties."""
    eligible = [a for a in adapters if a["up"] and a["type"] in (6, 71) and
                not any(word in (a["name"] + " " + a["description"]).casefold() for word in VIRTUAL_NAMES)]
    eligible.sort(key=lambda a: (not a["gateway"], a["metric"], a["name"]))
    result = []
    for adapter in eligible:
        for address in adapter["addresses"]:
            if usable_ipv4(address) and address not in result:
                result.append(address)
    return result


def windows_adapters():
    # SDK layout: https://learn.microsoft.com/windows/win32/api/iptypes/ns-iptypes-ip_adapter_addresses_lh
    # Only the prefix through Ipv4Metric is required. Windows 10/11 expose this prefix.
    class SocketAddress(ct.Structure):
        _fields_ = [("pointer", ct.c_void_p), ("length", ct.c_int)]

    class Unicast(ct.Structure):
        pass
    Unicast._fields_ = [("alignment", ct.c_uint64), ("next", ct.POINTER(Unicast)), ("address", SocketAddress)]

    class Adapter(ct.Structure):
        pass
    Adapter._fields_ = [
        ("length", ct.c_uint32), ("index", ct.c_uint32), ("next", ct.POINTER(Adapter)),
        ("adapter_name", ct.c_char_p), ("unicast", ct.POINTER(Unicast)),
        ("anycast", ct.c_void_p), ("multicast", ct.c_void_p), ("dns", ct.c_void_p),
        ("dns_suffix", ct.c_wchar_p), ("description", ct.c_wchar_p), ("name", ct.c_wchar_p),
        ("mac", ct.c_ubyte * 8), ("mac_length", ct.c_uint32), ("flags", ct.c_uint32),
        ("mtu", ct.c_uint32), ("type", ct.c_uint32), ("status", ct.c_uint32),
        ("ipv6_index", ct.c_uint32), ("zones", ct.c_uint32 * 16), ("prefix", ct.c_void_p),
        ("tx_speed", ct.c_uint64), ("rx_speed", ct.c_uint64), ("wins", ct.c_void_p),
        ("gateway", ct.c_void_p), ("metric", ct.c_uint32),
    ]
    api = ct.WinDLL("iphlpapi.dll").GetAdaptersAddresses
    api.argtypes = [ct.c_uint32, ct.c_uint32, ct.c_void_p, ct.c_void_p, ct.POINTER(ct.c_uint32)]
    api.restype = ct.c_uint32
    size = ct.c_uint32(15 * 1024)
    for _ in range(3):
        buffer = ct.create_string_buffer(size.value)
        status = api(socket.AF_INET, 0x8E, None, buffer, ct.byref(size))
        if status == 111:  # ERROR_BUFFER_OVERFLOW: retry the size reported by Windows.
            continue
        if status == 232:  # ERROR_NO_DATA
            return []
        if status:
            raise OSError(status, "GetAdaptersAddresses failed")
        result = []
        pointer = ct.cast(buffer, ct.POINTER(Adapter))
        while pointer:
            adapter = pointer.contents
            if adapter.length < Adapter.metric.offset + 4:
                raise OSError("Unsupported Windows adapter structure")
            addresses = []
            unicast = adapter.unicast
            while unicast:
                entry = unicast.contents
                if entry.address.pointer and entry.address.length >= 8:
                    raw = ct.string_at(entry.address.pointer, 8)
                    if int.from_bytes(raw[:2], "little") == socket.AF_INET:
                        addresses.append(socket.inet_ntoa(raw[4:8]))
                unicast = entry.next
            result.append({"name": adapter.name or "", "description": adapter.description or "",
                           "type": adapter.type, "up": adapter.status == 1, "metric": adapter.metric,
                           "gateway": bool(adapter.gateway), "addresses": addresses})
            pointer = adapter.next
        return result
    raise OSError("Network adapter list changed repeatedly")


def lan_addresses():
    if os.name == "nt":
        try:
            # A successful enumeration with no LAN must not fall back to VPN addresses.
            return select_lan_addresses(windows_adapters()) or ["127.0.0.1"]
        except OSError:
            pass
    # Conservative compatibility fallback; never choose the proxy's default route.
    try:
        addresses = [item[4][0] for item in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    except OSError:
        addresses = []
    return list(dict.fromkeys(address for address in addresses if usable_ipv4(address))) or ["127.0.0.1"]
