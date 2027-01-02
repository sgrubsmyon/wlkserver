#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(dirname "${BASH_SOURCE[0]}")"

echo ""
echo "***"
echo "*** MIGRATION 01: DATETIME TO TIMESTAMP ***"
echo "***"
$SCRIPT_DIR/01_datetime_to_timestamp/migrate.sh
echo ""
echo "***"
echo "*** MIGRATION 02: USER AUTH ***"
echo "***"
$SCRIPT_DIR/02_user_auth/migrate.sh
echo ""
echo "***"
echo "*** MIGRATION 03: VOUCHER COUNTER ***"
echo "***"
$SCRIPT_DIR/03_gutschein_counter/migrate.sh
echo ""
echo "***"
echo "*** MIGRATION 04: ARTIKEL BIO/VEGAN ***"
echo "***"
$SCRIPT_DIR/04_artikel_bio_vegan/migrate.sh
echo ""
echo "***"
echo "*** MIGRATION 05: DROP LEGACY TRAINING TABLES ***"
echo "***"
$SCRIPT_DIR/05_drop_training_tables/migrate.sh
echo ""
echo "***"
echo "*** MIGRATION 06: RECEIPT PDF TOKENS ***"
echo "***"
$SCRIPT_DIR/06_verkauf_pdf/migrate.sh
echo ""
echo "***"
echo "*** MIGRATION 07: RECEIPT DISPLAY/PRINT STATE ***"
echo "***"
$SCRIPT_DIR/07_verkauf_pdf_display/migrate.sh
echo ""
echo "***"
echo "*** MIGRATION 08: RECHNUNGS_NR TO BELEG_NR ***"
echo "***"
$SCRIPT_DIR/08_beleg_nr/migrate.sh
echo ""
echo "***"
echo "*** MIGRATION 09: ARTIKEL KOMMENTARE ***"
echo "***"
$SCRIPT_DIR/09_artikel_kommentare/migrate.sh
echo ""
echo "***"
echo "*** MIGRATION 10: TERMINAL VARIABLEN ***"
echo "***"
$SCRIPT_DIR/10_terminal/migrate.sh
echo ""
echo "***"
echo "*** MIGRATION 11: TERMINAL VARIABLEN ***"
echo "***"
$SCRIPT_DIR/11_einheiten_g_ml/migrate.sh
echo ""
echo "***"
echo "*** MIGRATION 12: TERMINAL VARIABLEN ***"
echo "***"
$SCRIPT_DIR/12_fhz_import/migrate.sh
echo ""
echo "***"
echo "*** MIGRATION 13: TERMINAL VARIABLEN ***"
echo "***"
$SCRIPT_DIR/13_user_prefs/migrate.sh
