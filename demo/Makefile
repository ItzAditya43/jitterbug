# source ~/qnx800/qnxsdp-env.sh && make      -> motorctl, actuatord, mapd for QNX 8.0 x86_64
V ?= gcc_ntox86_64
CFLAGS ?= -O2 -Wall -Wextra -std=gnu11
all: motorctl actuatord mapd
motorctl: motorctl.c
	qcc -V$(V) $(CFLAGS) -DROLE_MOTORCTL -o $@ $< -lm
actuatord: motorctl.c
	qcc -V$(V) $(CFLAGS) -DROLE_ACTUATORD -o $@ $<
mapd: motorctl.c
	qcc -V$(V) $(CFLAGS) -DROLE_MAPD -o $@ $<
clean:
	rm -f motorctl actuatord mapd
.PHONY: all clean
