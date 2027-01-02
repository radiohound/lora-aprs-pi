"""Bluetooth LE TNC: KISS over Bluetooth LE (github.com/hessu/aprs-specs, BLE-KISS-API.md), so a phone APRS app (aprs.fi, PocketPacket, RadioMail)
sees every packet this station hears and can have its own messages sent through it. The same service as the pager (github.com/radiohound/lora-aprs-pager).

The Pi's Bluetooth is run by BlueZ; this module talks to it over D-Bus (python3-dbus and python3-gi, both from apt):
  * a GATT server with the BLE-KISS service: the phone WRITES KISS to one characteristic and gets NOTIFICATIONS from the other;
  * an advertisement, so the phone can find "LoRa APRS Pi XXXX";
  * a pairing agent that can only DISPLAY a passkey: the phone asks the user to type it. The write characteristic needs an
    authenticated (passkey) link, which BlueZ enforces, so a phone that has not paired with the passkey cannot send anything.
While a phone is pairing the passkey comes up in a window on the station's web page (and is written to the journal).

BlueZ needs the Pi's onboard Bluetooth (Raspberry Pi 3, 4, 5, Zero W/2 W) or a USB Bluetooth 4.0+ adapter.
Nothing here runs unless the setting is on; without the D-Bus libraries it reports why and the station carries on.
"""

import collections
import logging
import queue
import subprocess
import threading
import time

from . import ax25kiss, phonelink

log = logging.getLogger("ble")

# The BLE-KISS service of the standard: the phone writes to ...0002 and listens to ...0003
SERVICE_UUID = "00000001-ba2a-46c9-ae49-01b0961f68bb"
WRITE_UUID = "00000002-ba2a-46c9-ae49-01b0961f68bb"
NOTIFY_UUID = "00000003-ba2a-46c9-ae49-01b0961f68bb"

BLUEZ = "org.bluez"
PASSKEY_SHOWN_S = 60              # a passkey stays on the web page this long, or until the pairing ends
OUT_MAX_BYTES = 16384             # KISS bytes waiting for the phone; more than this and the oldest packets are dropped
CHUNK_MAX = 180                   # the most bytes in one notification (the pager uses the same)
CHUNK_DEFAULT = 20                # until the phone's MTU is known (a write tells us)


def adapter_name(mac_tail):
    return "LoRa APRS Pi %s" % mac_tail


def has_unpaired(objects):
    """Whether a connected device in BlueZ's object list has not paired: it can listen, but BlueZ drops what it writes."""
    for ifaces in objects.values():
        dev = ifaces.get("org.bluez.Device1")
        if dev and dev.get("Connected") and not dev.get("Paired"):
            return True
    return False


class BleTnc:
    """start() runs the Bluetooth side in its own thread; forward() hands it a packet for the phone; take() returns packets the phone wrote."""

    def __init__(self, name):
        self.name = name
        self.state = "off"            # off | starting | advertising | connected | listening | unavailable
        self.error = None
        self.from_phone = queue.Queue(maxsize=16)       # TNC2 packets the phone wrote (bytes)
        self.commands = queue.Queue(maxsize=80)         # command 6 frames of the LAPRS app (phonelink.py)
        self.counts = {"to_phone": 0, "from_phone": 0}
        self._decoder = ax25kiss.KissDecoder()
        self._out = collections.deque()                 # KISS chunks waiting for notification
        self._out_bytes = 0
        self._lock = threading.Lock()
        self._connected = set()
        self._subscribed = False
        self._mtu = 23
        self._passkey = None            # (passkey, time shown)
        self._paired_at = None          # when a phone last finished pairing
        self._thread = None
        self._loop = None
        self._stopped = threading.Event()
        self._ready = threading.Event()
        self._glib = None
        self._app = None
        self._unpaired = False
        self._objects = None               # asks BlueZ for its object list, set up in the Bluetooth thread
        self._pairing_device = None        # BlueZ's name for the phone the passkey is being shown for

    # ---- called from the station ----

    def start(self):
        if self._thread:
            return
        self.state, self.error = "starting", None
        self._stopped.clear()
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, name="ble", daemon=True)
        self._thread.start()

    def stop(self):
        self._stopped.set()
        loop = self._loop
        if loop is not None:
            loop.quit()
        if self._thread:
            self._thread.join(timeout=5)
        self._thread = None
        self._loop = None
        self.state, self._subscribed = "off", False
        self._unpaired, self._objects = False, None
        self._passkey = self._paired_at = None
        self._connected.clear()

    def forward(self, tnc2):
        """A packet the station heard or sent, for the phone (TNC2 bytes). Dropped when no phone is listening."""
        if not self._subscribed:
            return
        frame = ax25kiss.tnc2_to_ax25(tnc2)
        if not frame:
            return
        self._queue_out(ax25kiss.kiss_encode(frame))
        self.counts["to_phone"] += 1

    def reply(self, kiss):
        """An answer to the app (phonelink.py), already a KISS frame."""
        if self._subscribed:
            self._queue_out(kiss)

    def _queue_out(self, kiss):
        with self._lock:
            chunk = max(CHUNK_DEFAULT, min(CHUNK_MAX, self._mtu - 3))
            for i in range(0, len(kiss), chunk):
                self._out.append(kiss[i:i + chunk])
            self._out_bytes += len(kiss)
            while self._out_bytes > OUT_MAX_BYTES and self._out:      # a phone that is not keeping up loses the oldest
                self._out_bytes -= len(self._out.popleft())
        glib = self._glib
        if glib:
            glib.idle_add(self._drain)

    def take(self):
        """The next packet the phone wrote (TNC2 bytes), or None."""
        try:
            return self.from_phone.get_nowait()
        except queue.Empty:
            return None

    def take_command(self):
        """The next command 6 frame the app wrote (bytes), or None."""
        try:
            return self.commands.get_nowait()
        except queue.Empty:
            return None

    def status(self):
        passkey, left = None, 0
        if self._passkey:
            remaining = PASSKEY_SHOWN_S - (time.monotonic() - self._passkey[1])
            if remaining > 0:
                passkey, left = "%06d" % self._passkey[0], round(remaining / PASSKEY_SHOWN_S, 2)
        paired = None if self._paired_at is None else int(time.monotonic() - self._paired_at)
        return {"state": self.state, "error": self.error, "name": self.name, "phones": len(self._connected),
                "listening": self._subscribed, "unpaired": self._unpaired, "to_phone": self.counts["to_phone"],
                "from_phone": self.counts["from_phone"],
                # for the page's pairing window: the number, how much of its time is left, and a pairing just done
                "passkey": passkey, "passkey_left": left, "paired_s_ago": paired}

    # ---- the Bluetooth thread ----

    def _run(self):
        try:
            self._serve()
        except Exception as exc:                        # no BlueZ, no adapter, no permission: say so and let the station carry on
            log.error("Bluetooth LE TNC is not available: %s", exc)
            self.state, self.error = "unavailable", str(exc)
        finally:
            self._subscribed = False
            self._glib = None

    def _serve(self):
        try:
            import dbus
            import dbus.mainloop.glib
            import dbus.service
            from gi.repository import GLib
        except ImportError as exc:
            raise RuntimeError("needs the packages python3-dbus and python3-gi (sudo apt install python3-dbus python3-gi): %s" % exc)

        try:                                            # a soft-blocked adapter can't be powered on; the box was ticked, so unblock it
            subprocess.run(["rfkill", "unblock", "bluetooth"], timeout=5, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("could not run rfkill: %s", exc)

        dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
        bus = dbus.SystemBus()
        mgr = dbus.Interface(bus.get_object(BLUEZ, "/"), "org.freedesktop.DBus.ObjectManager")
        adapter = None
        for path, ifaces in mgr.GetManagedObjects().items():
            if "org.bluez.GattManager1" in ifaces and "org.bluez.LEAdvertisingManager1" in ifaces:
                adapter = str(path)
                break
        if not adapter:
            raise RuntimeError("no Bluetooth LE adapter found (is bluetooth.service running, and is the adapter blocked? try: rfkill unblock bluetooth)")
        props = dbus.Interface(bus.get_object(BLUEZ, adapter), "org.freedesktop.DBus.Properties")
        props.Set("org.bluez.Adapter1", "Powered", dbus.Boolean(True))
        props.Set("org.bluez.Adapter1", "Pairable", dbus.Boolean(True))
        props.Set("org.bluez.Adapter1", "PairableTimeout", dbus.UInt32(0))
        try:
            props.Set("org.bluez.Adapter1", "Alias", self.name)
        except dbus.DBusException:
            pass

        tnc = self
        glib = self._glib = GLib
        self._objects = mgr.GetManagedObjects

        class Agent(dbus.service.Object):
            """Capability DisplayOnly: BlueZ makes the phone ask for a passkey and tells us what it is."""
            @dbus.service.method("org.bluez.Agent1", in_signature="", out_signature="")
            def Release(self):
                pass

            @dbus.service.method("org.bluez.Agent1", in_signature="ouq", out_signature="")
            def DisplayPasskey(self, device, passkey, entered):
                if entered == 0 or tnc._passkey is None or tnc._passkey[0] != int(passkey):
                    log.info("pairing: type the passkey %06d on the phone", int(passkey))
                tnc._passkey, tnc._pairing_device = (int(passkey), time.monotonic()), str(device)

            @dbus.service.method("org.bluez.Agent1", in_signature="os", out_signature="")
            def DisplayPinCode(self, device, pincode):
                tnc._passkey, tnc._pairing_device = (int(pincode) if str(pincode).isdigit() else 0, time.monotonic()), str(device)

            @dbus.service.method("org.bluez.Agent1", in_signature="ou", out_signature="")
            def RequestConfirmation(self, device, passkey):
                raise dbus.DBusException("org.bluez.Error.Rejected")         # "just works"/numeric comparison is never accepted: it proves nothing

            @dbus.service.method("org.bluez.Agent1", in_signature="o", out_signature="")
            def RequestAuthorization(self, device):
                raise dbus.DBusException("org.bluez.Error.Rejected")

            @dbus.service.method("org.bluez.Agent1", in_signature="os", out_signature="")
            def AuthorizeService(self, device, uuid):
                if str(uuid).lower() != SERVICE_UUID and "1800" not in str(uuid) and "1801" not in str(uuid):
                    raise dbus.DBusException("org.bluez.Error.Rejected")

            @dbus.service.method("org.bluez.Agent1", in_signature="", out_signature="")
            def Cancel(self):
                tnc._passkey = None

        class Characteristic(dbus.service.Object):
            def __init__(self, index, uuid, flags):
                self.path = "/org/loraaprs/service0/char%d" % index
                self.uuid, self.flags = uuid, flags
                dbus.service.Object.__init__(self, bus, self.path)

            def props(self):
                return {"org.bluez.GattCharacteristic1": {
                    "Service": dbus.ObjectPath("/org/loraaprs/service0"), "UUID": self.uuid,
                    "Flags": dbus.Array(self.flags, signature="s")}}

            @dbus.service.method("org.freedesktop.DBus.Properties", in_signature="s", out_signature="a{sv}")
            def GetAll(self, interface):
                return self.props()["org.bluez.GattCharacteristic1"]

            @dbus.service.method("org.bluez.GattCharacteristic1", in_signature="a{sv}", out_signature="ay")
            def ReadValue(self, options):
                tnc._note_mtu(options)
                return dbus.Array([], signature="y")

            @dbus.service.method("org.bluez.GattCharacteristic1", in_signature="aya{sv}", out_signature="")
            def WriteValue(self, value, options):
                tnc._note_mtu(options)
                tnc._note_write(str(options["device"]) if "device" in options else None)
                tnc._written(bytes(bytearray(value)))

            @dbus.service.method("org.bluez.GattCharacteristic1", in_signature="", out_signature="")
            def StartNotify(self):
                tnc._subscribed = True
                tnc._update_state()
                log.info("phone is listening")

            @dbus.service.method("org.bluez.GattCharacteristic1", in_signature="", out_signature="")
            def StopNotify(self):
                tnc._subscribed = False
                tnc._update_state()

            @dbus.service.signal("org.freedesktop.DBus.Properties", signature="sa{sv}as")
            def PropertiesChanged(self, interface, changed, invalidated):
                pass

            def notify(self, data):
                self.PropertiesChanged("org.bluez.GattCharacteristic1", {"Value": dbus.Array([dbus.Byte(b) for b in data], signature="y")}, [])

        class Service(dbus.service.Object):
            def __init__(self):
                self.path = "/org/loraaprs/service0"
                dbus.service.Object.__init__(self, bus, self.path)

            def props(self):
                return {"org.bluez.GattService1": {"UUID": SERVICE_UUID, "Primary": dbus.Boolean(True)}}

            @dbus.service.method("org.freedesktop.DBus.Properties", in_signature="s", out_signature="a{sv}")
            def GetAll(self, interface):
                return self.props()["org.bluez.GattService1"]

        class Application(dbus.service.Object):
            def __init__(self, parts):
                self.parts = parts
                dbus.service.Object.__init__(self, bus, "/org/loraaprs")

            @dbus.service.method("org.freedesktop.DBus.ObjectManager", out_signature="a{oa{sa{sv}}}")
            def GetManagedObjects(self):
                return {dbus.ObjectPath(p.path): p.props() for p in self.parts}

        class Advertisement(dbus.service.Object):
            path = "/org/loraaprs/adv0"

            def __init__(self):
                dbus.service.Object.__init__(self, bus, self.path)

            @dbus.service.method("org.freedesktop.DBus.Properties", in_signature="s", out_signature="a{sv}")
            def GetAll(self, interface):
                return {"Type": "peripheral", "ServiceUUIDs": dbus.Array([SERVICE_UUID], signature="s"), "LocalName": tnc.name}

            @dbus.service.method("org.bluez.LEAdvertisement1", in_signature="", out_signature="")
            def Release(self):
                pass

        service = Service()
        write_ch = Characteristic(0, WRITE_UUID, ["write", "write-without-response", "encrypt-authenticated-write"])
        notify_ch = Characteristic(1, NOTIFY_UUID, ["read", "notify"])
        app = self._app = Application([service, write_ch, notify_ch])
        self._notify_ch = notify_ch
        agent = Agent(bus, "/org/loraaprs/agent")
        adv = Advertisement()

        def on_props(iface, changed, invalidated, path=None):
            if iface != "org.bluez.Device1":
                return
            if "Connected" in changed:
                if changed["Connected"]:
                    self._connected.add(str(path))
                    log.info("phone connected")
                else:
                    self._connected.discard(str(path))
                    self._subscribed = bool(self._connected) and self._subscribed
                    self._passkey = None
                    self._mtu = 23
                    log.info("phone disconnected")
                self._update_state()
            if changed.get("Paired"):
                self._note_paired()

        watch = bus.add_signal_receiver(on_props, dbus_interface="org.freedesktop.DBus.Properties", signal_name="PropertiesChanged",
                                        path_keyword="path")

        am = dbus.Interface(bus.get_object(BLUEZ, "/org/bluez"), "org.bluez.AgentManager1")
        am.RegisterAgent("/org/loraaprs/agent", "DisplayOnly")
        am.RequestDefaultAgent("/org/loraaprs/agent")
        gatt = dbus.Interface(bus.get_object(BLUEZ, adapter), "org.bluez.GattManager1")
        le = dbus.Interface(bus.get_object(BLUEZ, adapter), "org.bluez.LEAdvertisingManager1")
        # BlueZ asks us for our objects before it answers a registration, so these two calls must not
        # block: the replies arrive through the main loop, which also serves those questions.
        self._loop = GLib.MainLoop()
        registered, failures = set(), []

        def done(what):
            registered.add(what)
            if len(registered) == 2:
                self.state = "advertising"
                log.info("Bluetooth LE TNC on, advertising as %s", self.name)

        def failed(what, exc):
            failures.append("could not register the %s: %s" % (what, exc))
            self._loop.quit()

        gatt.RegisterApplication("/org/loraaprs", {}, reply_handler=lambda: done("service"),
                                 error_handler=lambda exc: failed("service", exc))
        le.RegisterAdvertisement(adv.path, {}, reply_handler=lambda: done("advertisement"),
                                 error_handler=lambda exc: failed("advertisement", exc))
        GLib.timeout_add(1000, self._tick)
        try:
            self._loop.run()
            if failures:
                raise RuntimeError(failures[0])
        finally:
            # the bus connection outlives this run: a receiver left on it would go on hearing signals after a restart
            for fn in (watch.remove, lambda: le.UnregisterAdvertisement(adv.path), lambda: gatt.UnregisterApplication("/org/loraaprs"),
                       lambda: am.UnregisterAgent("/org/loraaprs/agent")):
                try:
                    fn()
                except Exception:
                    pass
            for obj in (adv, agent, app, write_ch, notify_ch, service):
                try:
                    obj.remove_from_connection()
                except Exception:
                    pass

    # ---- helpers that run in the Bluetooth thread ----

    def _note_paired(self):
        self._passkey, self._paired_at = None, time.monotonic()
        log.info("phone paired")

    def _note_write(self, device):
        """A write needs the passkey-paired link, so one from the phone being paired means the pairing went through. It is the
        only sign for a phone BlueZ still remembers: its "Paired" does not change."""
        if self._passkey is not None and (device is None or self._pairing_device in (None, device)):
            self._note_paired()

    def _tick(self):
        if self._stopped.is_set() and self._loop:
            self._loop.quit()
            return False
        self._check_pairing()
        if self._out:
            self._drain()
        return True

    def _check_pairing(self):
        """Asked for, not taken from signals: a phone's first connection does not always announce itself as a change."""
        if not self._objects:
            return
        try:
            self._unpaired = has_unpaired(self._objects())
        except Exception as exc:
            log.debug("could not ask BlueZ about pairing: %s", exc)

    def _note_mtu(self, options):
        mtu = options.get("mtu") if options else None
        if mtu:
            self._mtu = int(mtu)

    def _update_state(self):
        if self.state in ("unavailable", "off", "starting"):
            return
        self.state = "listening" if self._subscribed else "connected" if self._connected else "advertising"

    def _written(self, data):
        for cmd, body in self._decoder.feed(data):
            if cmd & 0x0F == phonelink.COMMAND and body:
                try:
                    self.commands.put_nowait(bytes(body))
                except queue.Full:
                    pass                                  # late speech is no use
                continue
            if cmd & 0x0F != 0:
                continue                                  # not a data frame (TNC settings and the like): ignored, as the standard says
            text = ax25kiss.ax25_to_tnc2(body)
            self.counts["from_phone"] += 1
            if text is None:
                log.info("phone wrote a frame that is not a UI packet (%d bytes): ignored", len(body))
                continue
            try:
                self.from_phone.put_nowait(text)
            except queue.Full:
                log.warning("phone packet dropped: too many waiting for the radio")

    def _drain(self):
        for _ in range(8):                                # a few notifications per pass; the timer comes back for the rest
            with self._lock:
                if not self._out or not self._subscribed:
                    if not self._subscribed:
                        self._out.clear()
                        self._out_bytes = 0
                    return False
                chunk = self._out.popleft()
                self._out_bytes -= len(chunk)
            try:
                self._notify_ch.notify(chunk)
            except Exception:
                log.exception("notification failed")
                return False
        return False
