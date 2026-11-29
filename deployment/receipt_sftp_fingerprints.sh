#!/bin/sh
# Print RECEIPT_PDF_SFTP_FINGERPRINTS for a host (default: webh05.biohost.net:22).
set -eu
host=${1:-webh05.biohost.net}
port=${2:-22}
fingerprints=$(ssh-keyscan -p "$port" "$host" 2>/dev/null | ssh-keygen -lf - | awk '{print $2}' | paste -sd, -)
echo "RECEIPT_PDF_SFTP_FINGERPRINTS=$fingerprints"
