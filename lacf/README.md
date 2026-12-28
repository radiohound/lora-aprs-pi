# LACF 3.0.0-dev.2 codec (vendored, experimental)

The C reference implementation of the LACF 3 frame (type `3C FF 03`), with the PPM payload files and tables, copied from
[moricef/aprs-compression-proposal](https://github.com/moricef/aprs-compression-proposal), branch `proposal-3.0.0-dev.2`,
commit `5b48f23`. MIT (see LICENSE). LACF is co-developed with Fabrice Morel, F4MLV (moricef).

Unchanged except the `#include` paths in `hbi.c` and `hbc.c`, which point at this folder.

| File here | Origin |
|---|---|
| `hb3.c`, `hb3.h` | `tools/hb3/` |
| `hbi.c`, `hbc.c`, `hb_payload.h` | `tools/hb/` |
| `aprs_ppm.c`, `aprs_ppm.h`, `aprs_ppm_model.h` | `reference/` |
| `model_hybridB_info_native.c`, `model_hybridB_comment.c`, `tocall_dev2.txt` | `tools/hybrid/tables/` |

`make` builds these into `liblacf.so`, which the station loads with Python's `ctypes`. The test vectors are in `tests/vectors/`.
