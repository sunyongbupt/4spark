#!/bin/bash
# NCCL 2.30.7 + sparkring dual-PCI-domain patch build (aarch64 / sm121)
exec > /tmp/nccl-build.log 2>&1
set -x
cd ~/nccl-build || exit 1
patch -p1 < ~/nccl-build.patch || { echo PATCH-FAILED; exit 1; }
g++ -std=c++11 -O2 -Wall -Wextra tests/routing_handle/compat.cc -o /tmp/routing-handle-test || { echo COMPILE-TEST-FAILED; exit 1; }
/tmp/routing-handle-test && echo ROUTING-HANDLE-TEST-PASS || { echo ROUTING-TEST-FAILED; exit 1; }
export CUDA_HOME=/usr/local/cuda
export CUDA_LIB=/usr/local/cuda/lib64
export PATH=$CUDA_HOME/bin:$PATH
make -j"$(nproc)" src.build NVCC_GENCODE='-gencode=arch=compute_121,code=sm_121' || { echo MAKE-FAILED; exit 1; }
mkdir -p ~/nccl-2.30.7
cp -a build/lib/libnccl.so* ~/nccl-2.30.7/
ls -la ~/nccl-2.30.7/
sha256sum ~/nccl-2.30.7/libnccl.so.2.30.7
grep -a -c SWITCHLESS_RING_ONLY ~/nccl-2.30.7/libnccl.so.2.30.7 && echo MARKER-PRESENT
echo NCCL-BUILD-DONE
