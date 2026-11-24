# Linux (development):     make
# QNX 8.0 x86_64 (QEMU):   source ~/qnx800/qnxsdp-env.sh && make qnx
# QNX 8.0 aarch64 (Pi 5):  source ~/qnx800/qnxsdp-env.sh && make qnx-arm

CFLAGS ?= -O2 -Wall -Wextra -std=gnu11

jb-probe: jb-probe.c
	$(CC) $(CFLAGS) -o $@ $< -lpthread

qnx: jb-probe.c
	qcc -Vgcc_ntox86_64 $(CFLAGS) -o jb-probe-x86_64 $<

qnx-arm: jb-probe.c
	qcc -Vgcc_ntoaarch64le $(CFLAGS) -o jb-probe-aarch64 $<

clean:
	rm -f jb-probe jb-probe-x86_64 jb-probe-aarch64

.PHONY: qnx qnx-arm clean
