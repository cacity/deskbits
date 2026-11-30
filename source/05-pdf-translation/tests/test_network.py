import unittest
from unittest.mock import patch

import network_addresses as net


def adapter(name, addresses, description="Ethernet", kind=6, up=True, gateway=True, metric=10):
    return dict(name=name, addresses=addresses, description=description, type=kind,
                up=up, gateway=gateway, metric=metric)


class AddressTests(unittest.TestCase):
    def test_proxy_default_route_and_wsl_are_excluded(self):
        items = [adapter("Mihomo", ["198.18.0.1"], "Meta Tunnel", metric=0),
                 adapter("vEthernet (WSL)", ["172.19.160.1"], "Hyper-V Virtual Ethernet Adapter"),
                 adapter("以太网", ["172.23.9.4"], "Realtek Gaming 2.5GbE Family Controller")]
        self.assertEqual(net.select_lan_addresses(items), ["172.23.9.4"])

    def test_benchmark_entire_range_and_special_addresses_excluded(self):
        for value in ["198.18.0.1", "198.19.255.254", "0.0.0.0", "127.0.0.1", "169.254.1.1", "224.0.0.1", "bad", "::1"]:
            self.assertFalse(net.usable_ipv4(value), value)

    def test_gateway_then_metric_and_wifi(self):
        items = [adapter("LAN", ["10.1.1.2"], gateway=False, metric=1),
                 adapter("Wi-Fi", ["192.168.2.3"], "Intel Wireless", kind=71, metric=50),
                 adapter("Ethernet", ["192.168.1.3"], metric=10)]
        self.assertEqual(net.select_lan_addresses(items), ["192.168.1.3", "192.168.2.3", "10.1.1.2"])

    def test_disconnected_and_other_virtual_adapters_excluded(self):
        items = [adapter("Ethernet", ["10.1.1.2"], up=False),
                 adapter("VMnet8", ["192.168.10.1"], "VMware Virtual Ethernet Adapter"),
                 adapter("WireGuard", ["10.2.2.2"]), adapter("Tunnel", ["10.3.3.3"], kind=131)]
        self.assertEqual(net.select_lan_addresses(items), [])

    def test_windows_no_lan_does_not_fall_back_to_vpn(self):
        with patch.object(net.os, "name", "nt"), patch.object(net, "windows_adapters", return_value=[]), \
                patch.object(net.socket, "getaddrinfo", side_effect=AssertionError("Must not resolve VPN")):
            self.assertEqual(net.lan_addresses(), ["127.0.0.1"])

    def test_duplicate_addresses_removed(self):
        self.assertEqual(net.select_lan_addresses([adapter("LAN", ["192.168.1.2", "192.168.1.2"])]), ["192.168.1.2"])
