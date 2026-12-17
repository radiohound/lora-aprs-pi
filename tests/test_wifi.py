"""WiFi and the hotspot fallback, against a pretend nmcli."""

import threading
import unittest
from unittest import mock

from lora_aprs_pi import wifi

SETTINGS = {"hotspot_ssid": "LoRa-APRS-Pi", "hotspot_password": "loraaprs"}


class FakeWifi(wifi.Wifi):
    """The real logic, with nmcli's answers made up."""

    def __init__(self, ap="yes", wlan="connected:Home", eth=None):
        self.ap, self.wlan, self.eth, self.calls = ap, wlan, eth, []
        with mock.patch("shutil.which", return_value=None):      # no nmcli: no thread is started
            super().__init__(SETTINGS)
        self.enabled = True

    def _nm(self, *args, timeout=40):
        self.calls.append(args)
        if "DEVICE,STATE,CONNECTION" in args:
            rows = [f"wlan0:{self.wlan}"] if self.wlan else []
            if self.eth:
                rows.append("eth0:connected:Wired connection 1")
            return "\n".join(rows + ["lo:unmanaged:"])
        if "WIFI-PROPERTIES.AP" in args:
            if self.ap is None:
                raise RuntimeError("unknown field")
            return f"WIFI-PROPERTIES.AP:{self.ap}\n"
        if "IP4.ADDRESS" in args:
            return f"{self.eth}/24\n" if args[-1] == "eth0" else "192.168.0.155/24\n"
        if args[:2] == ("connection", "up"):
            if self.ap == "no":
                raise RuntimeError("No suitable device found for this connection")
            self.wlan = f"connected:{wifi.HOTSPOT}"
        if args[:3] == ("device", "wifi", "connect"):
            raise RuntimeError("Secrets were required, but not provided")
        return ""

    def hotspot_tries(self):
        return sum(1 for c in self.calls if c[:3] == ("connection", "up", wifi.HOTSPOT))

    def run_for(self, seconds):
        """The watch loop for this long on a pretend clock (it looks every 15 s)."""
        now = [1000.0]

        def wait(step):
            now[0] += step
            return now[0] > 1000 + seconds
        with mock.patch.object(wifi.time, "time", lambda: now[0]), mock.patch.object(wifi.time, "monotonic", lambda: now[0]), \
                mock.patch.object(wifi.time, "sleep", lambda s: None), mock.patch.object(self._stop, "wait", wait):
            self._watch()


class TestHotspotFallback(unittest.TestCase):
    def test_wifi_down_and_no_cable_starts_the_hotspot_once(self):
        w = FakeWifi(wlan="disconnected:")
        w.run_for(200)
        self.assertEqual(w.hotspot_tries(), 1)
        self.assertEqual(w.status()["mode"], "hotspot")

    def test_no_hotspot_while_ethernet_is_connected(self):
        w = FakeWifi(wlan="disconnected:", eth="192.168.0.154")
        with self.assertLogs("wifi", "INFO") as logs:
            w.run_for(3600)
        self.assertEqual(w.hotspot_tries(), 0)
        self.assertEqual(len(logs.output), 1)                    # said once, not every 15 s
        self.assertIn("Ethernet", logs.output[0])
        w.eth = None                                             # the cable is pulled
        w.run_for(200)
        self.assertEqual(w.hotspot_tries(), 1)

    def test_adapter_that_cannot_be_a_hotspot_is_not_asked(self):
        w = FakeWifi(ap="no", wlan="disconnected:")
        with self.assertLogs("wifi", "INFO") as logs:
            w.run_for(3600)
        self.assertEqual((w.hotspot_tries(), len(logs.output)), (0, 1))
        self.assertIn("can't be a hotspot", logs.output[0])
        self.assertIn("nothing was changed", w.switch_to_hotspot())

    def test_unknown_adapter_is_tried(self):
        w = FakeWifi(ap=None, wlan="disconnected:")
        w.run_for(200)
        self.assertEqual(w.hotspot_tries(), 1)

    def test_connected_wifi_is_left_alone(self):
        w = FakeWifi()
        w.run_for(3600)
        self.assertEqual(w.hotspot_tries(), 0)

    def test_failed_join_brings_the_hotspot_back_only_when_needed(self):
        for ap, eth, want in (("yes", None, 1), ("yes", "10.0.0.5", 0), ("no", None, 0)):
            w = FakeWifi(ap=ap, wlan="disconnected:", eth=eth)
            with mock.patch.object(wifi.time, "sleep", lambda s: None), self.assertLogs("wifi", "ERROR"):
                w._connect("Cabin", "wrong")
            self.assertEqual(w.hotspot_tries(), want, (ap, eth))
            self.assertIn("Could not join Cabin", w.status()["note"])


class TestStatus(unittest.TestCase):
    def test_what_the_page_gets(self):
        st = FakeWifi(ap="no", eth="192.168.0.154").status()
        self.assertEqual((st["mode"], st["ip"], st["ethernet"], st["can_hotspot"], st["adapter"]),
                         ("client", "192.168.0.155", "192.168.0.154", False, True))
        st = FakeWifi(wlan=None).status()
        self.assertEqual((st["mode"], st["adapter"], st["can_hotspot"], st["ethernet"]), ("none", False, False, None))

    def test_join_message_says_how_to_get_back(self):
        with mock.patch.object(threading.Thread, "start"):
            self.assertIn("hotspot comes back", FakeWifi().connect("X", "y"))
            self.assertIn("192.168.0.154", FakeWifi(eth="192.168.0.154").connect("X", "y"))
            self.assertIn("Ethernet cable", FakeWifi(ap="no").connect("X", "y"))


if __name__ == "__main__":
    unittest.main()
