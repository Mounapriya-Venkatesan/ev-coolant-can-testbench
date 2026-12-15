#!/bin/sh
# Create a virtual SocketCAN interface on Linux (needs root). Then run, for example:
#   python -m coolbench run --interface socketcan --channel vcan0 --out reports/vcan
set -e
modprobe vcan
ip link add dev vcan0 type vcan 2>/dev/null || true
ip link set up vcan0
ip -details link show vcan0
