# Builds lora_conc, the bridge to an SX1302 concentrator (RAK2287 and similar).
#   make            fetch Semtech's sx1302_hal V2.1.0, patch it for the RAK2287, build lora_conc
#   make clean      remove lora_conc and the HAL build (keeps the download)
#   make distclean  also remove the downloaded HAL
#
# The patch lets the HAL start without the STTS751 temperature sensor that the
# Semtech reference board has and the RAK2287 does not.

HAL_TAG  = V2.1.0
HAL_URL  = https://github.com/Lora-net/sx1302_hal.git
HAL      = sx1302_hal
CC      ?= gcc
CFLAGS  ?= -O2 -Wall -Wextra -std=gnu99

all: lora_conc

$(HAL)/.patched:
	rm -rf $(HAL)
	git clone --quiet --depth 1 --branch $(HAL_TAG) $(HAL_URL) $(HAL)
	patch -d $(HAL) -p1 < sx1302_hal-rak2287.patch
	touch $@

$(HAL)/libloragw/libloragw.a: $(HAL)/.patched
	$(MAKE) -s -C $(HAL)/libtools all
	$(MAKE) -s -C $(HAL)/libloragw all

lora_conc: lora_conc.c $(HAL)/libloragw/libloragw.a
	$(CC) $(CFLAGS) -I$(HAL)/libloragw/inc -I$(HAL)/libloragw -I$(HAL)/libtools/inc -o $@ lora_conc.c \
	    -L$(HAL)/libloragw -L$(HAL)/libtools -lloragw -ltinymt32 -lparson -lbase64 -lrt -lm -lpthread

clean:
	rm -f lora_conc
	-[ -d $(HAL) ] && $(MAKE) -s -C $(HAL)/libloragw clean && $(MAKE) -s -C $(HAL)/libtools clean

distclean:
	rm -rf lora_conc $(HAL)

.PHONY: all clean distclean
