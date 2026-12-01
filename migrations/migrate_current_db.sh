#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(dirname "${BASH_SOURCE[0]}")"

# Start empty: the dump only recreates the tables it contains, so tables added
# by later migrations (verkauf_pdf) would survive with foreign keys pointing at
# columns the dump renames back, and every old migration would fail.
echo "***"
echo "*** DROP AND RECREATE DATABASE kasse ***"
echo "***"
mysql --defaults-extra-file=~/.my.kassenadmin.cnf -u kassenadmin -e \
    "DROP DATABASE IF EXISTS kasse; CREATE DATABASE kasse CHARACTER SET utf8 COLLATE utf8_general_ci;"

echo "***"
echo "*** LOAD CURRENT DB ***"
echo "***"
$SCRIPT_DIR/../../git/preisaenderung_00_import_recent_db_dump_with_credentials.sh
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
