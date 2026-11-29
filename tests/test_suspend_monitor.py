"""Read-only logind subscriptions with no host power or D-Bus changes."""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtWidgets import QApplication
from pomera.power import SuspendMonitor


class FakeBus:
    def __init__(self, connected=True, subscribes=True):
        self.connected = connected
        self.subscribes = subscribes
        self.connections = []
        self.disconnections = []

    def isConnected(self):
        return self.connected

    def connect(self, *args):
        self.connections.append(args)
        return self.subscribes

    def disconnect(self, *args):
        self.disconnections.append(args)
        return True


class SuspendMonitorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_delivers_both_edges_and_unsubscribes_on_close(self):
        bus = FakeBus()
        monitor = SuspendMonitor(platform="linux", bus=bus)
        events = []
        monitor.sleepingChanged.connect(events.append)
        self.assertTrue(monitor.available)
        self.assertEqual(bus.connections[0][:-1], SuspendMonitor.ADDRESS)
        deliver = bus.connections[0][-1]
        deliver(True)
        deliver(False)
        self.assertEqual(events, [True, False])
        monitor.close()
        monitor.close()
        deliver(False)
        self.assertEqual(events, [True, False])
        self.assertEqual(bus.disconnections, bus.connections)
        self.assertFalse(monitor.available)

    def test_unavailable_bus_or_subscription_is_nonfatal(self):
        for connected, subscribes in ((False, True), (True, False)):
            bus = FakeBus(connected, subscribes)
            monitor = SuspendMonitor(platform="linux", bus=bus)
            self.assertFalse(monitor.available)
            monitor.close()
            self.assertEqual(bus.disconnections, [])

    def test_optional_qtdbus_import_can_be_missing(self):
        with patch.dict("sys.modules", {"PyQt5.QtDBus": None}):
            monitor = SuspendMonitor(platform="linux")
        self.assertFalse(monitor.available)
        monitor.close()

    def test_non_linux_never_connects(self):
        bus = FakeBus()
        monitor = SuspendMonitor(platform="darwin", bus=bus)
        self.assertFalse(monitor.available)
        self.assertEqual(bus.connections, [])
        monitor.close()

    def test_only_lid_open_property_emits_and_close_disconnects_both_sources(self):
        bus = FakeBus()
        monitor = SuspendMonitor(platform="linux", bus=bus)
        opened = []
        monitor.lidOpened.connect(lambda: opened.append(True))
        self.assertEqual(bus.connections[1][:-1], SuspendMonitor.LID_ADDRESS)
        deliver = bus.connections[1][-1]
        for interface, values in (("other", {"LidIsClosed": False}),
                                  ("org.freedesktop.UPower", {"OnBattery": False}),
                                  ("org.freedesktop.UPower", {"LidIsClosed": True}),
                                  ("org.freedesktop.UPower", {"LidIsClosed": "false"})):
            deliver(interface, values, [])
        self.assertFalse(opened)
        deliver("org.freedesktop.UPower", {"LidIsClosed": False}, [])
        self.assertEqual(opened, [True])
        monitor.close()
        deliver("org.freedesktop.UPower", {"LidIsClosed": False}, [])
        self.assertEqual(opened, [True])
        self.assertEqual(bus.connections, bus.disconnections)


if __name__ == "__main__":
    unittest.main()
