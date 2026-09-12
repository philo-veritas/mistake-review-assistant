#!/usr/bin/env bash
set -euo pipefail

CERT_NAME=homework.philoveritas.com
CERT_DIR=/root/top-maker-deploy/ssl/homework
LINEAGE="${RENEWED_LINEAGE:-/etc/letsencrypt/live/${CERT_NAME}}"

if [[ "${LINEAGE##*/}" != "${CERT_NAME}" ]]; then
  exit 0
fi

install -m 644 "${LINEAGE}/fullchain.pem" "${CERT_DIR}/fullchain.pem"
install -m 600 "${LINEAGE}/privkey.pem" "${CERT_DIR}/privkey.pem"
docker exec wondertok-nginx nginx -t
docker exec wondertok-nginx nginx -s reload
