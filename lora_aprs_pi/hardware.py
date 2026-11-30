"""LoRa HAT wiring profiles. Pin numbers are BCM GPIO numbers.

Power: the web page asks for power at the antenna. Ebyte E22 modules put an
external amplifier after the SX126x chip, so the chip itself must be set
lower than that. Each profile gives the amplifier gain and the most the
chip may be driven, and `chip_power()` works out the chip setting.

The RAK2287 is a different kind of board: an SX1302 LoRaWAN concentrator that
hears SF5 to SF12 at once. It is driven by concentrator/lora_conc (see
sx1302.py), and its power comes from RAK's TX gain table, given here as
(dBm at the connector, PA on, SX1250 power index) rows.

The 33 dBm modules (E22-400M33S, E22-900M33S) have about 25 dB of gain and
must not have the chip driven above about 8 to 9 dBm. The 30 dBm modules
(E22-400M30S, E22-900M30S) have about 8 dB of gain and take the chip's full
22 dBm. The gains are approximate: measure your own output if it matters.
"""

PROFILES = {
    "meshadv_m33s": {
        "label": "MeshAdv-Pi HAT, E22 33 dBm module (E22-400M33S / 900M33S)",
        "spi_bus": 0, "spi_dev": 0, "spi_hz": 2_000_000,
        "cs": 21, "reset": 18, "irq": 16, "busy": 20, "tx_en": 13, "rx_en": 12,
        "tcxo_volts": 1.8,
        "pa_gain_db": 25, "max_chip_dbm": 8,
    },
    "meshadv_m30s": {
        "label": "MeshAdv-Pi HAT, E22 30 dBm module (E22-400M30S / 900M30S)",
        "spi_bus": 0, "spi_dev": 0, "spi_hz": 2_000_000,
        "cs": 21, "reset": 18, "irq": 16, "busy": 20, "tx_en": 13, "rx_en": 12,
        "tcxo_volts": 1.8,
        "pa_gain_db": 8, "max_chip_dbm": 22,
    },
    "custom": {
        "label": "Other SX1262 / SX1268 board (enter the pins)",
        "spi_bus": 0, "spi_dev": 0, "spi_hz": 2_000_000,
        "cs": 8, "reset": 25, "irq": 24, "busy": 23, "tx_en": -1, "rx_en": -1,
        "tcxo_volts": 1.8,
        # Starts low on purpose: an unknown module may have a big amplifier after the chip.
        "pa_gain_db": 0, "max_chip_dbm": 8,
    },
}

# ---- SX1302 concentrators (RAK2287) ----
# Radio settings from RAK's rak_common_for_gateway (rak2287 global_conf.eu_433 / us_902_928).
# The 915 MHz module runs its SX1250 in differential input mode; the 433 MHz one in single input.
RAK2287_BANDS = {
    "433": {"single_input": True, "rssi_offset": -207.0,
            "tx_min_hz": 433_050_000, "tx_max_hz": 434_900_000,
            "tx_lut": [(-6, 0, 0), (-3, 0, 1), (0, 0, 2), (3, 1, 3), (6, 1, 4), (10, 1, 5), (11, 1, 6),
                       (12, 1, 7), (13, 1, 8), (14, 1, 9), (16, 1, 10), (20, 1, 11), (23, 1, 12),
                       (25, 1, 13), (26, 1, 14), (27, 1, 15)]},
    "915": {"single_input": False, "rssi_offset": -215.4,
            "tx_min_hz": 902_000_000, "tx_max_hz": 928_000_000,
            "tx_lut": [(12, 1, 6), (13, 1, 7), (14, 1, 8), (15, 1, 9), (16, 1, 10), (17, 1, 11),
                       (18, 1, 12), (19, 1, 13), (20, 1, 14), (21, 1, 15), (22, 1, 16), (23, 1, 17),
                       (24, 1, 18), (25, 1, 19), (26, 1, 21), (27, 1, 22)]},
}
CONCENTRATOR_BOARDS = {
    # RAK2287 / RAK5146 Pi HAT: SPI 0.0, reset GPIO 17 (active high)
    "rak2287": ("RAK2287 SX1302 concentrator, {band} MHz (RAK Pi HAT)", 0, 0, 17),
    # Nebra Indoor / Outdoor Hotspot Gen 1 (Raspberry Pi CM3 carrier) with a RAK2287 card in its
    # concentrator slot. Nebra's hardware definitions (hm-pyhelper): spidev1.2, reset GPIO 38.
    "nebra_cm3_rak2287": ("Nebra Hotspot Gen 1 (CM3) with a RAK2287 {band} MHz card", 1, 2, 38),
}
for _key, (_label, _bus, _dev, _reset) in CONCENTRATOR_BOARDS.items():
    for _band, _radio in RAK2287_BANDS.items():
        PROFILES[f"{_key}_{_band}"] = dict(
            _radio, label=_label.format(band=_band) + " - hears SF5 to SF12 at once",
            driver="sx1302", radio="sx1250", spi_bus=_bus, spi_dev=_dev, reset=_reset, power_en=-1,
            tx_lut=list(_radio["tx_lut"]), pa_gain_db=0,
            max_chip_dbm=max(row[0] for row in _radio["tx_lut"]))
# keep "custom" last in the board list
PROFILES["custom"] = PROFILES.pop("custom")

DEFAULT_PROFILE = "meshadv_m33s"   # the safe choice: a 30 dBm module on it just runs low
PIN_KEYS = ("cs", "reset", "irq", "busy", "tx_en", "rx_en")
CUSTOM_KEYS = PIN_KEYS + ("spi_bus", "spi_dev", "pa_gain_db", "max_chip_dbm", "tcxo_volts")
CHIP_MIN_DBM = -9


def is_concentrator(prof):
    return prof.get("driver") == "sx1302"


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


def chip_power(antenna_dbm, prof):
    """Chip setting (dBm) for the wanted antenna power, kept inside the safe range."""
    want = round(antenna_dbm - prof["pa_gain_db"])
    return int(max(CHIP_MIN_DBM, min(prof["max_chip_dbm"], want)))


def antenna_power(chip_dbm, prof):
    """Approximate power at the antenna for a chip setting."""
    return chip_dbm + prof["pa_gain_db"]
