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
    "rak2287_433": {
        "label": "RAK2287 SX1302 concentrator, 433 MHz (RAK Pi HAT) - hears SF5 to SF12 at once",
        "driver": "sx1302",
        "spi_bus": 0, "spi_dev": 0,
        "reset": 17, "power_en": -1,
        "radio": "sx1250", "single_input": True, "rssi_offset": -207.0,
        "tx_min_hz": 433_050_000, "tx_max_hz": 434_900_000,
        # RAK's EU433 table (rak_common_for_gateway, rak2287 global_conf.eu_433.json)
        "tx_lut": [(-6, 0, 0), (-3, 0, 1), (0, 0, 2), (3, 1, 3), (6, 1, 4), (10, 1, 5), (11, 1, 6),
                   (12, 1, 7), (13, 1, 8), (14, 1, 9), (16, 1, 10), (20, 1, 11), (23, 1, 12),
                   (25, 1, 13), (26, 1, 14), (27, 1, 15)],
        "pa_gain_db": 0, "max_chip_dbm": 27,
    },
    "nebra_e106_433": {
        # The same SX1302 as the RAK2287, on the LoRa slot of a Nebra Outdoor Gen 1 miner (Compute
        # Module 3). Needs dtoverlay=spi1-3cs; spidev1.2 and GPIO 38 are from Nebra's hm-pyhelper.
        "label": "Nebra Outdoor Gen 1 miner, Ebyte E106-433G27P2 SX1302 module - hears SF5 to SF12 at once",
        "driver": "sx1302",
        "spi_bus": 1, "spi_dev": 2,
        "reset": 38, "power_en": -1,
        "radio": "sx1250", "single_input": True,
        "rssi_offset": -207.0,                       # RAK's value: not calibrated for the E106
        "tx_min_hz": 433_050_000, "tx_max_hz": 434_900_000,
        # RAK's EU433 rows up to power index 9, the highest tried on the air. Ebyte's own table was
        # not found, so the dBm are labels: the real output may be well above them (similar 915 MHz
        # modules give about 24 dBm at index 9). Measure it before adding the rows above this.
        "tx_lut": [(-6, 0, 0), (-3, 0, 1), (0, 0, 2), (3, 1, 3), (6, 1, 4), (10, 1, 5), (11, 1, 6),
                   (12, 1, 7), (13, 1, 8), (14, 1, 9)],
        "pa_gain_db": 0, "max_chip_dbm": 14,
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


def chip_power(antenna_dbm, prof):
    """Chip setting (dBm) for the wanted antenna power, kept inside the safe range."""
    want = round(antenna_dbm - prof["pa_gain_db"])
    chip = int(max(CHIP_MIN_DBM, min(prof["max_chip_dbm"], want)))
    if prof.get("tx_lut"):
        chip = table_level(chip, [row[0] for row in prof["tx_lut"]])
    return chip


def antenna_power(chip_dbm, prof):
    """Approximate power at the antenna for a chip setting."""
    return chip_dbm + prof["pa_gain_db"]
