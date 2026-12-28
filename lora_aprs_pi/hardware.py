"""LoRa HAT wiring profiles. Pin numbers are BCM GPIO numbers.

Power: the web page asks for power at the antenna. Ebyte E22 modules put an
external amplifier after the SX126x chip, so the chip itself must be set
lower than that. Each profile gives the amplifier gain and the most the
chip may be driven, and `chip_power()` works out the chip setting.

SX1302 LoRaWAN concentrators, which hear SF5 to SF12 at once, are a different
kind of board, driven by concentrator/lora_conc (see sx1302.py). They are plug-in
modules on a HAT: the HAT decides the pins (CONCENTRATOR_HATS), the module the
frequency and power (CONCENTRATOR_MODULES), and PROFILES gets every pairing.
A module's power comes from its TX gain table, (dBm at the connector, PA on,
SX1250 power index) rows.

The 33 dBm modules (E22-400M33S, E22-900M33S) have about 25 dB of gain and
must not have the chip driven above about 8 to 9 dBm. The 30 dBm modules
(E22-400M30S, E22-900M30S) have about 8 dB of gain and take the chip's full
22 dBm. The gains are approximate: measure your own output if it matters.
"""

import os

# Labels: a board's names only the board and a module's only the radio module, even where the maker
# sells a HAT under its module's name. "about" is the small print: what it is sold as, band, power.

_MESHADV = {"spi_bus": 0, "spi_dev": 0, "spi_hz": 2_000_000,
            "cs": 21, "reset": 18, "irq": 16, "busy": 20, "tx_en": 13, "rx_en": 12, "tcxo_volts": 1.8}
LORA_HATS = {"meshadv": {"label": "MeshAdv-Pi HAT"}}
LORA_MODULES = {
    # Measured on one module, 433.775 MHz, 5 V from a power bank (20 December 2026): chip setting and
    # the power at the antenna connector. Ebyte gives no table. The module never reached 33 dBm: at chip 22
    # it made 30.3. The curve covers chips 0 to 22 (every 2 dB to 22); below 0 it is extended at the first slope (a guess),
    # above 22 it stays level. The chip limit is 22 (the chip's own maximum, which that module was run at
    # for many beacons with no sign of trouble); Ebyte gives no official drive level.
    "e22_m33s": {"label": "E22-400M33S / E22-900M33S", "about": "33 dBm (2 W) modules.",
                 "pa_gain_db": 13, "max_chip_dbm": 22,
                 "power_curve": [(0, 14.07), (2, 15.89), (4, 17.63), (6, 19.31), (8, 21.09), (10, 22.96),
                                 (12, 24.32), (14, 25.84), (16, 27.17), (18, 28.56), (19, 29.02), (20, 29.52),
                                 (21, 29.97), (22, 30.27)]},
    # One M30S module, measured the same way (20 December 2026). It reads below Ebyte's manual at higher
    # drive (27.7 at chip 18 where the manual says 30.0) and stops rising near 29.1 at chip 22.
    # Only four points so far: below chip 4 the curve is extended at the first slope (a guess).
    "e22_m30s": {"label": "E22-400M30S / E22-900M30S", "about": "30 dBm (1 W) modules.",
                 "pa_gain_db": 8, "max_chip_dbm": 22,
                 "power_curve": [(4, 17.59), (10, 22.53), (18, 27.68), (22, 29.09)]},
}

PROFILES = {
    # the 33 dBm module is first, so it is what a newly picked MeshAdv starts with: the safe one
    f"meshadv_{_m[4:]}": {**_MESHADV, **_mod, "hat": "meshadv", "module": _m,
                          "label": f"MeshAdv-Pi HAT, {_mod['label']}"}
    for _m, _mod in LORA_MODULES.items()
}
PROFILES.update({
    "custom": {
        "label": "Other board (enter the pins)",
        "about": "For a board with an SX1262 or SX1268 chip.",
        "spi_bus": 0, "spi_dev": 0, "spi_hz": 2_000_000,
        "cs": 8, "reset": 25, "irq": 24, "busy": 23, "tx_en": -1, "rx_en": -1,
        "tcxo_volts": 1.8,
        # Starts low on purpose: an unknown module may have a big amplifier after the chip.
        "pa_gain_db": 0, "max_chip_dbm": 8,
    },
})

# Only HATs whose pins are in the maker's own documents or code. Don't add one from a copied
# script: Semtech's defaults (reset 23, "power enable" 18) are wrong for most HATs, and on the
# Seeed and Elecrow HATs GPIO 18 is an output of another chip. power_en stays -1 unless that HAT
# is known to have such a pin.
CONCENTRATOR_HATS = {
    "rak_hat": {
        "label": "RAK Pi HAT",
        "about": "Sold as the RAK2287 / RAK5146 Pi HAT. Not the older RAK2245 or RAK2247 Pi HAT.",
        "spi_bus": 0, "spi_dev": 0, "reset": 17, "power_en": -1,
    },
    "seeed_wm1302": {
        "label": "Seeed Pi HAT",
        "about": "Sold as the WM1302 Pi HAT.",
        "spi_bus": 0, "spi_dev": 0, "reset": 17, "power_en": -1,
    },
    "elecrow_lr1302": {
        "label": "Elecrow Pi HAT",
        "about": "Sold as the LR1302 LoRaWAN HAT.",
        "spi_bus": 0, "spi_dev": 0, "reset": 17, "power_en": -1,
    },
    "nebra_hat": {
        "label": "Nebra Pi HAT",
        "about": "Also called the Helium Hotspot HAT.",
        "spi_bus": 0, "spi_dev": 0, "reset": 22, "power_en": -1,
    },
    "nebra_outdoor1": {
        # needs dtoverlay=spi1-3cs; spidev1.2 and GPIO 38 are from Nebra's hm-pyhelper
        "label": "Nebra Outdoor Gen 1 miner",
        "about": "The one with a Compute Module 3.",
        "spi_bus": 1, "spi_dev": 2, "reset": 38, "power_en": -1,
        # GPIO 38 belongs to the WiFi chip on ordinary Pis: never touch it there
        "only_model": "Compute Module 3",
        "wrong_model": "This choice is only for the Nebra miner with its Compute Module 3. "
                       "On other Pis its reset pin belongs to the WiFi. Choose your HAT instead",
    },
}

# The RAK2287L (433 MHz) is far weaker than RAK's EU433 table claims (labels up to 27). Measured on
# one module in a RAK Pi HAT at 433.775 MHz: index 5 2.5, 7 3.8, 9 4.9, 10 5.0, 11 5.4, 12 6.4,
# 13 7.4, 15 8.7 dBm. Index 14 (8.1) and everything below 5 are interpolated or extended from the
# slope. Index 9 and 11 are left out, two labels would be alike. Rows are (dBm, PA on, power index).
_LUT_433 = [(-1, 0, 0), (0, 0, 2), (1, 1, 3), (2, 1, 5), (3, 1, 6), (4, 1, 7), (5, 1, 10),
            (6, 1, 12), (7, 1, 13), (8, 1, 14), (9, 1, 15)]

# The E106's own table, (dBm, PA on, power index): RAK's labels read about 6 dB high on it.
# Indices 9 to 19 were measured on one module at 433.775 MHz (15.2, 15.8, 16.7, 17.6, 18.6, 19.5,
# 20.5, -, 22.3, 23.4, 24.1 dBm). Index 16 (21.4) is left out, two labels would be alike.
# Index 20 added only 0.4 dB, so nothing above 19 is offered. Below 9 the labels are estimates.
# The radio library takes 16 rows at most.
_LUT_E106 = [(0, 0, 2), (10, 1, 4), (11, 1, 5), (12, 1, 6), (13, 1, 7), (14, 1, 8),
             (15, 1, 9), (16, 1, 10), (17, 1, 11), (18, 1, 12), (19, 1, 13), (20, 1, 14),
             (21, 1, 15), (22, 1, 17), (23, 1, 18), (24, 1, 19)]

CONCENTRATOR_MODULES = {
    "rak2287_433": {
        "label": "RAK2287L",
        "about": "The 433 MHz (EU433), SPI version. Makes about 9 dBm (8 mW) at most, as measured on one module.",
        "radio": "sx1250", "single_input": True, "rssi_offset": -207.0,
        "tx_min_hz": 433_050_000, "tx_max_hz": 434_900_000,
        "tx_lut": _LUT_433,
        "pa_gain_db": 0, "max_chip_dbm": 9,
    },
    "e106_433": {
        "label": "E106-433G27P2",
        "about": "Made by Ebyte, 433 MHz. Up to about 24 dBm (250 mW), as measured on one module.",
        "radio": "sx1250", "single_input": True,
        "rssi_offset": -207.0,                       # RAK's value: not calibrated for the E106
        "tx_min_hz": 433_050_000, "tx_max_hz": 434_900_000,
        "tx_lut": _LUT_E106,
        "pa_gain_db": 0, "max_chip_dbm": 24,
    },
}

# Pairings tried on real hardware. They keep the names they had before the HAT and the module
# were chosen separately, so saved settings still work.
_TRIED = {("rak_hat", "rak2287_433"): "rak2287_433", ("nebra_outdoor1", "e106_433"): "nebra_e106_433"}

for _h, _hat in CONCENTRATOR_HATS.items():
    for _m, _mod in CONCENTRATOR_MODULES.items():
        PROFILES[_TRIED.get((_h, _m), f"{_h}+{_m}")] = {
            **_hat, **_mod, "driver": "sx1302", "hat": _h, "module": _m, "tried": (_h, _m) in _TRIED,
            "label": f"{_hat['label']}, {_mod['label']}"}

DEFAULT_PROFILE = "meshadv_m33s"   # a MeshAdv starts on the 33S; both E22s now allow the same chip power
PIN_KEYS = ("cs", "reset", "irq", "busy", "tx_en", "rx_en")
CUSTOM_KEYS = PIN_KEYS + ("spi_bus", "spi_dev", "pa_gain_db", "max_chip_dbm", "tcxo_volts")
CHIP_MIN_DBM = -9


def is_concentrator(prof):
    return prof.get("driver") == "sx1302"


def pi_model():
    """This computer's model, such as "Raspberry Pi 4 Model B Rev 1.4"; "" when it can't be read."""
    try:
        with open("/proc/device-tree/model", "rb") as f:
            return f.read().decode("ascii", "replace").strip("\0 \n")
    except OSError:
        return ""


SPI1_3CS_PINS = range(16, 22)         # what dtoverlay=spi1-3cs uses: three chip selects, MISO, MOSI, SCLK


def is_nebra_outdoor():
    """A Compute Module 3 with the SPI port of the Nebra Outdoor's concentrator slot turned on."""
    return "Compute Module 3" in pi_model() and os.path.exists("/dev/spidev1.2")


def wrong_pi(prof):
    """Why this board must not be used on this computer, or None. A board that needs a certain Pi
    is refused when the model can't be read: its pins may belong to something else.

    On the Nebra Outdoor it's the other way round: the other HATs' pins are its concentrator's
    SPI port. A board with typed-in pins is refused there only when it uses one of those."""
    need = prof.get("only_model")
    if need:
        return prof["wrong_model"] if need not in pi_model() else None
    if is_nebra_outdoor() and ("cs" not in prof or prof.get("hat") or is_concentrator(prof)
                               or any(prof.get(k, -1) in SPI1_3CS_PINS for k in PIN_KEYS)):
        return ("This Pi is a Nebra miner, and this board would take over the pins of its gateway module. "
                "Choose Nebra Outdoor Gen 1 miner")
    return None


def resolve(radio_cfg):
    """The profile for these settings, with custom pins and limits applied."""
    name = radio_cfg.get("profile", DEFAULT_PROFILE)
    prof = dict(PROFILES.get(name, PROFILES[DEFAULT_PROFILE]))
    if name == "custom":
        custom = radio_cfg.get("custom", {})
        for key in PIN_KEYS + ("spi_bus", "spi_dev", "max_chip_dbm"):
            if key in custom:
                prof[key] = int(custom[key])
        for key in ("pa_gain_db", "tcxo_volts"):
            if key in custom:
                prof[key] = float(custom[key])
        prof["max_chip_dbm"] = max(CHIP_MIN_DBM, min(22, prof["max_chip_dbm"]))
    return prof


def table_level(want, levels):
    """The strongest of a board's fixed levels not above the wanted one, or the weakest level.
    (lora_conc picks from the gain table by the same rule.)"""
    below = [x for x in levels if x <= want]
    return max(below) if below else min(levels)


def power_levels(prof):
    """For a board with a TX gain table: the antenna powers (dBm) it can send, lowest first.
    None for a board that can be set in 1 dB steps."""
    lut = prof.get("tx_lut")
    return sorted(row[0] + prof["pa_gain_db"] for row in lut) if lut else None


def _curve_dbm(chip, curve):
    """Antenna power on a measured curve of (chip, dBm) points: straight lines between them, the first
    slope continued below the first point, level above the last."""
    if chip >= curve[-1][0]:
        return curve[-1][1]
    i = max(1, next((n for n, (c, _) in enumerate(curve) if c > chip), len(curve) - 1))
    (c0, p0), (c1, p1) = curve[i - 1], curve[i]
    return p0 + (chip - c0) * (p1 - p0) / (c1 - c0)


def chip_power(antenna_dbm, prof):
    """Chip setting (dBm) for the wanted antenna power, kept inside the safe range."""
    if prof.get("power_curve"):
        ok = [c for c in range(CHIP_MIN_DBM, int(prof["max_chip_dbm"]) + 1) if antenna_power(c, prof) <= antenna_dbm + 0.5]
        return max(ok) if ok else CHIP_MIN_DBM
    want = round(antenna_dbm - prof["pa_gain_db"])
    chip = int(max(CHIP_MIN_DBM, min(prof["max_chip_dbm"], want)))
    if prof.get("tx_lut"):
        chip = table_level(chip, [row[0] for row in prof["tx_lut"]])
    return chip


def antenna_power(chip_dbm, prof):
    """Approximate power at the antenna for a chip setting."""
    if prof.get("power_curve"):
        return round(_curve_dbm(chip_dbm, prof["power_curve"]), 1)
    return chip_dbm + prof["pa_gain_db"]


def antenna_by_chip(prof):
    """The antenna power for each chip setting the board allows, for the web pages."""
    return {c: antenna_power(c, prof) for c in range(CHIP_MIN_DBM, int(prof["max_chip_dbm"]) + 1)}
