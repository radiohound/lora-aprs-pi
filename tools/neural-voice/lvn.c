// Neural voice for LoRa: FARGAN (from Opus) behind a 2400 bit/s quantizer, 6 bytes for every 20 ms of 16 kHz speech.
// Nothing is carried from one 6-byte frame to the next in the bits themselves.
//
// The bits, most significant first: pitch 6, pitch difference 2, voicing 2, mean spectrum 10+10+10, spectrum difference 8.
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "fargan.h"
#include "lpcnet.h"

#define NC 18
#define KEEP 8
#define EXPORT __attribute__((visibility("default")))

static const int SIZES[4] = {1024, 1024, 1024, 256};
static float *BOOK[4];          // three stages for the mean of two spectra, one for half their difference

EXPORT int lvn_load(const char *path) {
    if (BOOK[0]) return 0;
    FILE *f = fopen(path, "rb");
    if (!f) return -1;
    float *b[4];
    for (int i = 0; i < 4; i++) {
        b[i] = malloc(sizeof(float) * NC * SIZES[i]);
        if (!b[i] || fread(b[i], sizeof(float) * NC, SIZES[i], f) != (size_t)SIZES[i]) { fclose(f); return -2; }
    }
    fclose(f);
    memcpy(BOOK, b, sizeof b);
    return 0;
}

static float dist(const float *a, const float *b) {
    float d = 0;
    for (int i = 0; i < NC; i++) d += (a[i] - b[i]) * (a[i] - b[i]);
    return d;
}

// Three stages, the best KEEP paths carried from each to the next.
static void search_mean(const float *x, int *index) {
    struct path { float res[NC], err; int idx[3]; } cur[KEEP], nxt[KEEP];
    int n = 1;
    memcpy(cur[0].res, x, sizeof cur[0].res);
    for (int s = 0; s < 3; s++) {
        int found = 0;
        for (int p = 0; p < n; p++)
            for (int c = 0; c < SIZES[s]; c++) {
                const float d = dist(cur[p].res, BOOK[s] + c * NC);
                if (found == KEEP && d >= nxt[KEEP - 1].err) continue;
                int at = found < KEEP ? found++ : KEEP - 1;
                while (at > 0 && nxt[at - 1].err > d) { nxt[at] = nxt[at - 1]; at--; }
                nxt[at] = cur[p];
                nxt[at].err = d;
                nxt[at].idx[s] = c;
                for (int i = 0; i < NC; i++) nxt[at].res[i] = cur[p].res[i] - BOOK[s][c * NC + i];
            }
        n = found;
        memcpy(cur, nxt, sizeof cur);
    }
    memcpy(index, cur[0].idx, sizeof cur[0].idx);
}

static int step_of(float v, float lo, float hi, int bits) {
    const int top = (1 << bits) - 1;
    const int i = (int)lrintf((v - lo) / ((hi - lo) / top));
    return i < 0 ? 0 : i > top ? top : i;
}
static float value_of(int i, float lo, float hi, int bits) { return lo + i * (hi - lo) / ((1 << bits) - 1); }

static const float PITCH_HALF[4] = {-.09f, -.02f, .02f, .09f};

typedef struct { LPCNetEncState *enc; } Encoder;
typedef struct { FARGANState fargan; int started; } Decoder;

EXPORT void *lvn_encoder(void) {
    Encoder *e = calloc(1, sizeof *e);
    if (e) e->enc = lpcnet_encoder_create();
    return e;
}

// pcm: 320 samples at 16 kHz -> 6 bytes
EXPORT void lvn_encode(void *state, const short *pcm, unsigned char *out) {
    Encoder *e = state;
    float f[2][NB_TOTAL_FEATURES], mean[NC], diff[NC];
    for (int k = 0; k < 2; k++) lpcnet_compute_single_frame_features(e->enc, pcm + k * 160, f[k], opus_select_arch());
    for (int i = 0; i < NC; i++) { mean[i] = (f[0][i] + f[1][i]) / 2; diff[i] = (f[1][i] - f[0][i]) / 2; }
    int m[3], d = 0;
    search_mean(mean, m);
    for (int c = 1; c < SIZES[3]; c++) if (dist(diff, BOOK[3] + c * NC) < dist(diff, BOOK[3] + d * NC)) d = c;
    const int pitch = step_of((f[0][NC] + f[1][NC]) / 2, -1.5f, 1.5f, 6);
    const float half = (f[1][NC] - f[0][NC]) / 2;
    int dp = 0;
    for (int i = 1; i < 4; i++) if (fabsf(half - PITCH_HALF[i]) < fabsf(half - PITCH_HALF[dp])) dp = i;
    const int voicing = step_of((f[0][NC + 1] + f[1][NC + 1]) / 2, -.5f, .5f, 2);
    unsigned long long v = pitch;
    v = v << 2 | dp; v = v << 2 | voicing;
    for (int s = 0; s < 3; s++) v = v << 10 | m[s];
    v = v << 8 | d;
    for (int i = 0; i < 6; i++) out[i] = v >> (40 - 8 * i);
}

EXPORT void *lvn_decoder(void) {
    Decoder *s = calloc(1, sizeof *s);
    if (s) fargan_init(&s->fargan);
    return s;
}

// 6 bytes -> what FARGAN works from: 20 numbers for each of the two 10 ms halves
EXPORT void lvn_features(const unsigned char *in, float *out) {
    unsigned long long v = 0;
    for (int i = 0; i < 6; i++) v = v << 8 | in[i];
    const int d = v & 255;
    int m[3];
    for (int i = 2; i >= 0; i--) m[i] = v >> (8 + 10 * (2 - i)) & 1023;
    const int voicing = v >> 38 & 3, dp = v >> 40 & 3, pitch = v >> 42 & 63;
    float f[2][NB_FEATURES];
    for (int i = 0; i < NC; i++) {
        const float mean = BOOK[0][m[0] * NC + i] + BOOK[1][m[1] * NC + i] + BOOK[2][m[2] * NC + i];
        f[0][i] = mean - BOOK[3][d * NC + i];
        f[1][i] = mean + BOOK[3][d * NC + i];
    }
    for (int k = 0; k < 2; k++) {
        f[k][NC] = value_of(pitch, -1.5f, 1.5f, 6) + (k ? PITCH_HALF[dp] : -PITCH_HALF[dp]);
        f[k][NC + 1] = value_of(voicing, -.5f, .5f, 2);
    }
    memcpy(out, f, sizeof f);
}

// 20 numbers -> 160 samples (10 ms). The receiver calls this itself to fill in for a lost frame.
EXPORT void lvn_synth(void *state, const float *feat, short *pcm) {
        Decoder *s = state;
        float out[LPCNET_FRAME_SIZE];
        if (!s->started) {
            float first[5 * NB_FEATURES], zeros[2 * LPCNET_FRAME_SIZE] = {0};
            for (int i = 0; i < 5; i++) memcpy(first + i * NB_FEATURES, feat, NB_FEATURES * sizeof(float));
            fargan_cont(&s->fargan, zeros, first);
            s->started = 1;
        }
        fargan_synthesize(&s->fargan, out, feat);
        for (int i = 0; i < LPCNET_FRAME_SIZE; i++) {
            float x = 32768.f * out[i];
            x = x > 32767 ? 32767 : x < -32767 ? -32767 : x;
            pcm[i] = (short)floorf(.5f + x);
        }
}

// 6 bytes -> 320 samples at 16 kHz
EXPORT void lvn_decode(void *state, const unsigned char *in, short *pcm) {
    float f[2][NB_FEATURES];
    lvn_features(in, f[0]);
    for (int k = 0; k < 2; k++) lvn_synth(state, f[k], pcm + k * LPCNET_FRAME_SIZE);
}

EXPORT void lvn_free_encoder(void *state) { Encoder *e = state; lpcnet_encoder_destroy(e->enc); free(e); }
EXPORT void lvn_free_decoder(void *state) { free(state); }

// 48 kHz to 16 kHz for the denoised microphone: n samples (a multiple of 3) in, n / 3 out. hist: 48 floats, zero at the start.
EXPORT void lvn_down(float *hist, const float *in, int n, short *out) {
    static float h[48];
    static int ready;
    if (!ready) {
        float sum = 0;
        for (int k = 0; k < 48; k++) {
            const float x = k - 23.5f;
            h[k] = sinf(3.14159265f * x / 3) / (3.14159265f * x) * (0.54f - 0.46f * cosf(6.2831853f * k / 47));
            sum += h[k];
        }
        for (int k = 0; k < 48; k++) h[k] /= sum;
        ready = 1;
    }
    for (int i = 0; i < n; i += 3) {
        memmove(hist, hist + 3, 45 * sizeof(float));
        memcpy(hist + 45, in + i, 3 * sizeof(float));
        float a = 0;
        for (int k = 0; k < 48; k++) a += h[k] * hist[47 - k];
        out[i / 3] = a > 32767 ? 32767 : a < -32767 ? -32767 : (short)a;
    }
}
