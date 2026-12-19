#!/usr/bin/env bash
set -euo pipefail

DATASET_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ARCHIVE="${DATASET_DIR}/siftsmall.tar.gz"
URL="ftp://ftp.irisa.fr/local/texmex/corpus/siftsmall.tar.gz"
EXPECTED_MD5="0b8324a7a82d7f2663d7dcbd57642df7"

if ! command -v wget >/dev/null; then
    printf 'ERROR: wget is required to download the official TEXMEX archive\n' >&2
    exit 1
fi

if [[ ! -f "${ARCHIVE}" ]] || \
   ! printf '%s  %s\n' "${EXPECTED_MD5}" "${ARCHIVE}" | md5sum --check --status; then
    rm -f -- "${ARCHIVE}"
    wget --output-document="${ARCHIVE}" "${URL}"
fi

printf '%s  %s\n' "${EXPECTED_MD5}" "${ARCHIVE}" | md5sum --check
tar -xzf "${ARCHIVE}" -C "${DATASET_DIR}"
printf 'SIFT-small extracted to %s\n' "${DATASET_DIR}/siftsmall"
