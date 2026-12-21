#!/bin/sh
# Install Montreal Forced Aligner and the English models into /opt/mfa.
# Safe to run again: an existing install only prints the version.
set -eu

PREFIX="${MFA_PREFIX:-/opt/mfa}"
export MFA_ROOT_DIR="${MFA_ROOT_DIR:-$PREFIX/models}"
mkdir -p "$MFA_ROOT_DIR"

if [ ! -x "$PREFIX/bin/mfa" ]; then
  echo "[mfa] installing Montreal Forced Aligner into $PREFIX"
  rm -rf "$PREFIX"
  curl -Ls https://micro.mamba.pm/api/micromamba/linux-64/latest | tar -xj -C /tmp bin/micromamba
  /tmp/bin/micromamba create -y -p "$PREFIX" -c conda-forge montreal-forced-aligner
  mkdir -p "$MFA_ROOT_DIR"
fi

export PATH="$PREFIX/bin:$PATH"
if [ ! -d "$MFA_ROOT_DIR/pretrained_models/acoustic" ]; then
  echo "[mfa] downloading english_us_arpa acoustic model and dictionary"
  mfa model download acoustic english_us_arpa
  mfa model download dictionary english_us_arpa
fi

echo "[mfa] $(mfa version)"
mfa model inspect acoustic english_us_arpa >/dev/null
echo "[mfa] english_us_arpa ready"
