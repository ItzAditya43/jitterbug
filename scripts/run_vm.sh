#!/bin/bash
# Boot a QNX 8.0 x86_64 image made by mkqnximage, headless, with user-mode networking (no root, no bridge):
# ssh is forwarded to localhost:2222 and the console goes to console.log in the image folder.
# VM_CPUS=12-15 pins QEMU to those host cores (fewer guest stalls).
#   scripts/run_vm.sh <image folder, where you ran mkqnximage>
set -euo pipefail
IMG=${1:?image folder (the one with output/ifs.bin)}
cd "$IMG"
KVM=(); [ -w /dev/kvm ] && KVM=(-enable-kvm -cpu host)
PIN=(); [ -n "${VM_CPUS:-}" ] && PIN=(taskset -c "$VM_CPUS")
exec "${PIN[@]}" qemu-system-x86_64 "${KVM[@]}" -smp 2 -m 1G -nographic \
  -drive file=output/disk-qemu.vmdk,if=ide,id=drv0 \
  -netdev user,id=net0,hostfwd=tcp:127.0.0.1:2222-:22 -device virtio-net-pci,netdev=net0 \
  -object rng-random,filename=/dev/urandom,id=rng0 -device virtio-rng-pci,rng=rng0 \
  -kernel output/ifs.bin -serial file:console.log -monitor none </dev/null
