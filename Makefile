# Shortcuts for trying and testing the station.
#   make test     run every test
#   make run      start the station in simulate mode (no radio needed)
#   make concentrator   build concentrator/lora_conc for a RAK2287 (SX1302)

test:
	python3 -m unittest discover -s tests -t . -v

run:
	python3 -m lora_aprs_pi --simulate --config ./dev-config.json --port 8080

concentrator:
	$(MAKE) -C concentrator

clean:
	$(MAKE) -C concentrator clean

.PHONY: test run clean concentrator
