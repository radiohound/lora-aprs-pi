/*
 * lora_conc: a small bridge between LoRa APRS Pi and an SX1302 concentrator
 * (RAK2287 and similar), built on Semtech's sx1302_hal (libloragw).
 *
 * Every 125 kHz "multi-SF" channel of the SX1302 demodulates SF5 through SF12
 * at the same time, so one channel on 433.775 MHz hears the whole LoRa APRS
 * mix (SF12 balloons and fixed stations, SF9/SF7 cars, ...) with no switching.
 *
 * The Python driver (lora_aprs_pi/sx1302.py) starts this program, resets the
 * concentrator first, and talks to it through lines of text:
 *
 *   to us (stdin):
 *     TX <freq_hz> <sf> <bw_khz> <cr 5..8> <power_dbm> <preamble> <payload hex>
 *     QUIT
 *
 *   from us (stdout):
 *     READY <eui>
 *     RX <freq_hz> <if_chain> <sf> <bw_khz> <cr> <ok|bad|none> <rssi_chan> <rssi_sig> <snr> <freq_offset_hz> <count_us> <payload hex>
 *     TXDONE <airtime_ms> <power_dbm>
 *     TXERR <reason>
 *     ERR <reason>        (fatal: the program exits after this)
 *
 * The HAL prints its own messages with printf, so stdout is moved to stderr
 * at start and the protocol has a private copy of the real stdout.
 *
 * Options:
 *   --spi PATH            SPI device (default /dev/spidev0.0)
 *   --radio TYPE          sx1250 (RAK2287, default), sx1255 or sx1257
 *   --single-input 0|1    SX1250 single-input mode (default 1, as RAK uses)
 *   --center HZ           centre frequency of radio 0 (required)
 *   --rssi-offset DB      board RSSI correction (default -207, RAK2287 433)
 *   --chan HZ             a multi-SF 125 kHz channel; repeat for up to 8
 *   --std HZ,SF,BW_KHZ[,SYNC]  the single-SF "LoRa service" channel (125/250/500 kHz); SYNC is its
 *                         LoRa sync word in hex (default 12, LoRa APRS; MeshCom and Meshtastic use 2b).
 *                         Only this channel gets the other sync word; the multi-SF channels stay on 0x12.
 *   --sf-min N --sf-max N SFs the multi-SF channels listen for (default 5..12)
 *   --lut LIST            TX gain table: "dBm:pa:pwr_idx,..." (SX1250) or
 *                         "dBm:pa:mix:dac:dig,..." (SX1255/SX1257)
 *   --tx-min HZ --tx-max HZ   transmit only inside this range
 *   --no-tx               receive only
 */

#define _GNU_SOURCE
#include <errno.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "loragw_hal.h"
#include "loragw_reg.h"

#define MAX_CHAN   LGW_MULTI_NB
#define RX_MAX     16
#define LINE_MAX_  700

static FILE *proto;                 /* the protocol's stdout */
static volatile sig_atomic_t quit_flag = 0;
static bool started = false;

static void on_signal(int sig) { (void)sig; quit_flag = 1; }

static void say(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    vfprintf(proto, fmt, ap);
    va_end(ap);
    fputc('\n', proto);
    fflush(proto);
}

static void die(const char *fmt, ...) {
    char msg[300];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(msg, sizeof msg, fmt, ap);
    va_end(ap);
    say("ERR %s", msg);
    if (started) {
        lgw_stop();
    }
    exit(1);
}

static double now_s(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec + ts.tv_nsec / 1e9;
}

static uint8_t bw_code(int khz) {
    switch (khz) {
        case 125: return BW_125KHZ;
        case 250: return BW_250KHZ;
        case 500: return BW_500KHZ;
        default:  return BW_UNDEFINED;
    }
}

static int bw_khz(uint8_t code) {
    switch (code) {
        case BW_125KHZ: return 125;
        case BW_250KHZ: return 250;
        case BW_500KHZ: return 500;
        default:        return 0;
    }
}

static uint8_t cr_code(int cr) {      /* 5..8 meaning 4/5..4/8 */
    switch (cr) {
        case 5: return CR_LORA_4_5;
        case 6: return CR_LORA_4_6;
        case 7: return CR_LORA_4_7;
        case 8: return CR_LORA_4_8;
        default: return CR_UNDEFINED;
    }
}

static int cr_value(uint8_t code) {
    switch (code) {
        case CR_LORA_4_5: return 5;
        case CR_LORA_4_6: return 6;
        case CR_LORA_4_7: return 7;
        case CR_LORA_4_8: return 8;
        default:          return 0;
    }
}

static void to_hex(const uint8_t *data, int n, char *out) {
    static const char digits[] = "0123456789ABCDEF";
    for (int i = 0; i < n; i++) {
        out[2 * i] = digits[data[i] >> 4];
        out[2 * i + 1] = digits[data[i] & 0x0F];
    }
    out[2 * n] = '\0';
}

static int from_hex(const char *hex, uint8_t *out, int max) {
    int n = 0;
    while (hex[0] && hex[1] && n < max) {
        unsigned v;
        if (sscanf(hex, "%2x", &v) != 1) {
            return -1;
        }
        out[n++] = (uint8_t)v;
        hex += 2;
    }
    return (*hex == '\0' || *hex == '\n' || *hex == '\r') ? n : -1;
}

static int parse_lut(const char *text, lgw_radio_type_t radio, struct lgw_tx_gain_lut_s *lut) {
    char buf[1024];
    strncpy(buf, text, sizeof buf - 1);
    buf[sizeof buf - 1] = '\0';
    memset(lut, 0, sizeof *lut);
    for (char *save = NULL, *tok = strtok_r(buf, ",", &save); tok; tok = strtok_r(NULL, ",", &save)) {
        if (lut->size >= TX_GAIN_LUT_SIZE_MAX) {
            return -1;
        }
        struct lgw_tx_gain_s *g = &lut->lut[lut->size];
        int p, a, b, c, d;
        if (radio == LGW_RADIO_TYPE_SX1250) {
            if (sscanf(tok, "%d:%d:%d", &p, &a, &b) != 3) {
                return -1;
            }
            g->rf_power = (int8_t)p;
            g->pa_gain = (uint8_t)a;
            g->pwr_idx = (uint8_t)b;
            g->dac_gain = 3;              /* unused by the SX1250, but the HAL checks them */
            g->mix_gain = 5;              /* (the packet forwarder sets the same) */
        } else {
            if (sscanf(tok, "%d:%d:%d:%d:%d", &p, &a, &b, &c, &d) != 5) {
                return -1;
            }
            g->rf_power = (int8_t)p;
            g->pa_gain = (uint8_t)a;
            g->mix_gain = (uint8_t)b;
            g->dac_gain = (uint8_t)c;
            g->dig_gain = (uint8_t)d;
        }
        lut->size++;
    }
    return lut->size > 0 ? 0 : -1;
}

/* ---- transmit ---- */

static uint32_t tx_min_hz = 0, tx_max_hz = 0xFFFFFFFF;
static bool tx_allowed = true;
static struct lgw_tx_gain_lut_s tx_lut;

static int lut_power(int want) {
    /* the strongest table entry not above the request, or the weakest entry */
    int best = -1000, lowest = 1000;
    for (int i = 0; i < tx_lut.size; i++) {
        int p = tx_lut.lut[i].rf_power;
        if (p <= want && p > best) best = p;
        if (p < lowest) lowest = p;
    }
    return best > -1000 ? best : lowest;
}

static void do_tx(const char *args) {
    unsigned long freq;
    int sf, bw, cr, power, preamble;
    char hex[LINE_MAX_];
    if (!tx_allowed) {
        say("TXERR transmit is turned off");
        return;
    }
    if (sscanf(args, "%lu %d %d %d %d %d %600s", &freq, &sf, &bw, &cr, &power, &preamble, hex) != 7) {
        say("TXERR bad TX command");
        return;
    }
    if (freq < tx_min_hz || freq > tx_max_hz) {
        say("TXERR %lu Hz is outside the transmit range %u..%u", freq, tx_min_hz, tx_max_hz);
        return;
    }
    if (sf < 5 || sf > 12 || bw_code(bw) == BW_UNDEFINED || cr_code(cr) == CR_UNDEFINED) {
        say("TXERR bad SF, bandwidth or coding rate");
        return;
    }

    struct lgw_pkt_tx_s pkt;
    memset(&pkt, 0, sizeof pkt);
    int n = from_hex(hex, pkt.payload, sizeof pkt.payload);
    if (n <= 0 || n > 255) {
        say("TXERR payload must be 1 to 255 bytes of hex");
        return;
    }
    pkt.size = (uint16_t)n;
    pkt.freq_hz = (uint32_t)freq;
    pkt.tx_mode = IMMEDIATE;
    pkt.rf_chain = 0;
    pkt.rf_power = (int8_t)lut_power(power);
    pkt.modulation = MOD_LORA;
    pkt.bandwidth = bw_code(bw);
    pkt.datarate = (uint32_t)sf;
    pkt.coderate = cr_code(cr);
    pkt.invert_pol = false;          /* LoRa APRS: standard IQ, like an end device */
    pkt.preamble = (uint16_t)(preamble < 6 ? 8 : preamble);
    pkt.no_crc = false;
    pkt.no_header = false;

    uint8_t st = TX_STATUS_UNKNOWN;
    if (lgw_status(0, TX_STATUS, &st) != LGW_HAL_SUCCESS || st != TX_FREE) {
        say("TXERR transmitter busy (status %u)", st);
        return;
    }
    uint32_t toa_ms = lgw_time_on_air(&pkt);
    double start = now_s();
    if (lgw_send(&pkt) != LGW_HAL_SUCCESS) {
        say("TXERR the concentrator refused the packet");
        return;
    }
    double deadline = start + toa_ms / 1000.0 * 1.5 + 2.0;
    usleep(1000);
    for (;;) {
        if (lgw_status(0, TX_STATUS, &st) == LGW_HAL_SUCCESS && st == TX_FREE) {
            break;
        }
        if (now_s() > deadline) {
            lgw_abort_tx(0);
            say("TXERR transmit did not finish in time");
            return;
        }
        usleep(5000);
    }
    say("TXDONE %u %d", toa_ms, pkt.rf_power);
}

/* ---- receive ---- */

static void do_rx(void) {
    static struct lgw_pkt_rx_s pkts[RX_MAX];
    int n = lgw_receive(RX_MAX, pkts);
    if (n < 0) {
        die("lgw_receive failed; the concentrator stopped answering");
    }
    for (int i = 0; i < n; i++) {
        struct lgw_pkt_rx_s *p = &pkts[i];
        if (p->modulation != MOD_LORA) {
            continue;
        }
        const char *crc = p->status == STAT_CRC_OK ? "ok" : p->status == STAT_CRC_BAD ? "bad" : "none";
        char hex[2 * 256 + 1];
        to_hex(p->payload, p->size > 255 ? 255 : p->size, hex);
        say("RX %u %u %u %d %d %s %.1f %.1f %.2f %d %u %s",
            p->freq_hz, p->if_chain, (unsigned)p->datarate, bw_khz(p->bandwidth), cr_value(p->coderate),
            crc, p->rssic, p->rssis, p->snr, (int)p->freq_offset, p->count_us, p->size ? hex : "-");
    }
}

/* ---- set-up ---- */

static void usage(void) {
    fprintf(stderr, "usage: lora_conc --center HZ --chan HZ [--chan HZ ...] [options]\n"
                    "see the comment at the top of lora_conc.c\n");
    exit(2);
}

int main(int argc, char **argv) {
    /* the protocol gets the real stdout; the HAL's printf chatter goes to stderr */
    int fd = dup(STDOUT_FILENO);
    if (fd < 0 || dup2(STDERR_FILENO, STDOUT_FILENO) < 0) {
        perror("dup");
        return 1;
    }
    proto = fdopen(fd, "w");

    const char *spi = "/dev/spidev0.0";
    const char *lut_text = "-6:0:0,-3:0:1,0:0:2,3:1:3,6:1:4,10:1:5,11:1:6,12:1:7,13:1:8,14:1:9,"
                           "16:1:10,20:1:11,23:1:12,25:1:13,26:1:14,27:1:15";   /* RAK2287 EU433 */
    lgw_radio_type_t radio = LGW_RADIO_TYPE_SX1250;
    bool single_input = true;
    long center = 0;
    float rssi_offset = -207.0f;
    long chans[MAX_CHAN];
    int nchan = 0;
    long std_hz = 0;
    int std_sf = 0, std_bw = 0;
    unsigned std_sync = 0x12;
    int sf_min = 5, sf_max = 12;

    for (int i = 1; i < argc; i++) {
        const char *a = argv[i];
        const char *v = (i + 1 < argc) ? argv[i + 1] : NULL;
        if (!strcmp(a, "--no-tx")) { tx_allowed = false; continue; }
        if (!v) usage();
        i++;
        if (!strcmp(a, "--spi")) spi = v;
        else if (!strcmp(a, "--radio")) {
            if (!strcmp(v, "sx1250")) radio = LGW_RADIO_TYPE_SX1250;
            else if (!strcmp(v, "sx1255")) radio = LGW_RADIO_TYPE_SX1255;
            else if (!strcmp(v, "sx1257")) radio = LGW_RADIO_TYPE_SX1257;
            else die("unknown radio type %s", v);
        }
        else if (!strcmp(a, "--single-input")) single_input = atoi(v) != 0;
        else if (!strcmp(a, "--center")) center = atol(v);
        else if (!strcmp(a, "--rssi-offset")) rssi_offset = (float)atof(v);
        else if (!strcmp(a, "--chan")) {
            if (nchan >= MAX_CHAN) die("at most %d multi-SF channels", MAX_CHAN);
            chans[nchan++] = atol(v);
        }
        else if (!strcmp(a, "--std")) {
            int got = sscanf(v, "%ld,%d,%d,%x", &std_hz, &std_sf, &std_bw, &std_sync);
            if (got < 3) die("--std wants HZ,SF,BW_KHZ[,SYNC]");
            if (std_sync > 0xFF) die("--std sync word is one byte");
        }
        else if (!strcmp(a, "--sf-min")) sf_min = atoi(v);
        else if (!strcmp(a, "--sf-max")) sf_max = atoi(v);
        else if (!strcmp(a, "--lut")) lut_text = v;
        else if (!strcmp(a, "--tx-min")) tx_min_hz = (uint32_t)atol(v);
        else if (!strcmp(a, "--tx-max")) tx_max_hz = (uint32_t)atol(v);
        else usage();
    }
    if (center <= 0 || (nchan == 0 && std_hz == 0)) {
        usage();
    }
    if (sf_min < 5 || sf_max > 12 || sf_min > sf_max) {
        die("SF range must be inside 5..12");
    }
    if (parse_lut(lut_text, radio, &tx_lut) != 0) {
        die("bad --lut table");
    }

    struct sigaction sa;
    memset(&sa, 0, sizeof sa);
    sa.sa_handler = on_signal;
    sigaction(SIGINT, &sa, NULL);
    sigaction(SIGTERM, &sa, NULL);
    signal(SIGPIPE, SIG_IGN);

    /* board: private LoRa sync word 0x12, as LoRa APRS uses, on every SF */
    struct lgw_conf_board_s board;
    memset(&board, 0, sizeof board);
    board.lorawan_public = false;
    board.clksrc = 0;
    board.full_duplex = false;
    board.com_type = LGW_COM_SPI;
    strncpy(board.com_path, spi, sizeof board.com_path - 1);
    if (lgw_board_setconf(&board) != LGW_HAL_SUCCESS) die("board configuration refused");

    /* radio 0 does everything; radio 1 stays off */
    struct lgw_conf_rxrf_s rf;
    memset(&rf, 0, sizeof rf);
    rf.enable = true;
    rf.freq_hz = (uint32_t)center;
    rf.rssi_offset = rssi_offset;
    rf.rssi_tcomp.coeff_c = 20.41f;      /* RAK's values; with no sensor the HAL uses 25 C */
    rf.rssi_tcomp.coeff_d = 2162.56f;
    rf.type = radio;
    rf.tx_enable = tx_allowed;
    rf.single_input_mode = single_input;
    if (lgw_rxrf_setconf(0, &rf) != LGW_HAL_SUCCESS) die("radio 0 configuration refused");
    memset(&rf, 0, sizeof rf);
    rf.enable = false;
    rf.type = radio;
    if (lgw_rxrf_setconf(1, &rf) != LGW_HAL_SUCCESS) die("radio 1 configuration refused");

    if (tx_allowed && lgw_txgain_setconf(0, &tx_lut) != LGW_HAL_SUCCESS) die("TX gain table refused");

    struct lgw_conf_demod_s demod;
    memset(&demod, 0, sizeof demod);
    for (int sf = sf_min; sf <= sf_max; sf++) {
        demod.multisf_datarate |= (uint8_t)(1 << (sf - 5));
    }
    if (lgw_demod_setconf(&demod) != LGW_HAL_SUCCESS) die("demodulator configuration refused");

    struct lgw_conf_rxif_s ifc;
    for (int i = 0; i < MAX_CHAN; i++) {
        memset(&ifc, 0, sizeof ifc);
        if (i < nchan) {
            ifc.enable = true;
            ifc.rf_chain = 0;
            ifc.freq_hz = (int32_t)(chans[i] - center);
        }
        if (lgw_rxif_setconf((uint8_t)i, &ifc) != LGW_HAL_SUCCESS) {
            die("channel %ld Hz is too far from the radio centre %ld Hz", i < nchan ? chans[i] : 0, center);
        }
    }
    /* IF 8: single-SF "LoRa service" channel, IF 9: FSK (unused) */
    memset(&ifc, 0, sizeof ifc);
    if (std_hz) {
        ifc.enable = true;
        ifc.rf_chain = 0;
        ifc.freq_hz = (int32_t)(std_hz - center);
        ifc.bandwidth = bw_code(std_bw);
        ifc.datarate = (uint32_t)std_sf;
        ifc.implicit_hdr = false;
        if (ifc.bandwidth == BW_UNDEFINED || std_sf < 5 || std_sf > 12) die("bad --std channel");
    }
    if (lgw_rxif_setconf(8, &ifc) != LGW_HAL_SUCCESS) die("single-SF channel refused (too far from centre?)");
    memset(&ifc, 0, sizeof ifc);
    if (lgw_rxif_setconf(9, &ifc) != LGW_HAL_SUCCESS) die("FSK channel configuration refused");

    if (lgw_start() != LGW_HAL_SUCCESS) {
        die("could not start the concentrator: check SPI is on, the reset pin, and that nothing else (a packet forwarder) is using it");
    }
    started = true;

    /* The HAL sets every receiver to the private sync word 0x12. A LoRa sync word byte 0xXY is
       detected as two peaks at positions 2*X and 2*Y (0x12 -> 2,4; 0x34 -> 6,8), so another word
       for the single-SF channel (0x2b -> 4,22) is two register writes. */
    if (std_hz && std_sync != 0x12) {
        int e = lgw_reg_w(SX1302_REG_RX_TOP_LORA_SERVICE_FSK_FRAME_SYNCH0_PEAK1_POS, (int32_t)((std_sync >> 4) * 2));
        e |= lgw_reg_w(SX1302_REG_RX_TOP_LORA_SERVICE_FSK_FRAME_SYNCH1_PEAK2_POS, (int32_t)((std_sync & 0x0F) * 2));
        if (e != LGW_REG_SUCCESS) die("could not set the single-SF channel's sync word");
        fprintf(stderr, "INFO: single-SF channel listens for sync word 0x%02X\n", std_sync);
    }

    uint64_t eui = 0;
    lgw_get_eui(&eui);
    say("READY %016llX", (unsigned long long)eui);

    char buf[LINE_MAX_];
    size_t used = 0;
    while (!quit_flag) {
        struct pollfd pfd = { .fd = STDIN_FILENO, .events = POLLIN };
        int r = poll(&pfd, 1, 10);
        if (r < 0 && errno != EINTR) {
            break;
        }
        if (r > 0) {
            ssize_t got = read(STDIN_FILENO, buf + used, sizeof buf - 1 - used);
            if (got <= 0) {
                break;                     /* the station went away: stop */
            }
            used += (size_t)got;
            buf[used] = '\0';
            char *nl;
            while ((nl = strchr(buf, '\n')) != NULL) {
                *nl = '\0';
                if (!strncmp(buf, "TX ", 3)) {
                    do_tx(buf + 3);
                } else if (!strncmp(buf, "QUIT", 4)) {
                    quit_flag = 1;
                }
                size_t rest = used - (size_t)(nl + 1 - buf);
                memmove(buf, nl + 1, rest + 1);
                used = rest;
            }
            if (used >= sizeof buf - 1) {
                used = 0;                  /* a line too long to be ours: drop it */
            }
        }
        do_rx();
    }
    lgw_stop();
    return 0;
}
