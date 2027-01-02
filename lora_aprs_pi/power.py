"""How strong a signal is, as dB to spare above what the receiver needs."""

import math

TARGET_MARGIN_DB = 10            # the margin worth keeping on a link
FLOOR_DBM = 10                   # the lowest antenna power suggested

# What the receiver needs at BW 125 kHz (SX126x): demodulation SNR limit and sensitivity.
REQUIRED_SNR = {7: -7.5, 8: -10, 9: -12.5, 10: -15, 11: -17.5, 12: -20}
SENSITIVITY_125 = {7: -124, 8: -127, 9: -130, 10: -133, 11: -135.5, 12: -137}


def margin_db(rssi, snr, sf, bw_khz=125):
    """How many dB above the receiver's limit a report is.

    SNR is the better measure for weak signals; above about +5 dB it stops
    growing, so a strong signal is judged by its RSSI over the sensitivity."""
    if snr >= 5:
        sens = SENSITIVITY_125[sf] + 10 * math.log10(bw_khz / 125.0)
        return rssi - sens
    return snr - REQUIRED_SNR[sf]
