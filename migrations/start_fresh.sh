#!/bin/bash

SCRIPT_DIR="$(dirname "${BASH_SOURCE[0]}")"

echo "***"
echo "*** LOAD OLD DB ***"
echo "***"
#echo "kassenadmin password:"
#mysql --local-infile -hlocalhost -ukassenadmin -p -e "source ../DB_Dump_kasse_mit_kompliziertester_Rechnung_Nr._57874.sql" kasse
mysql --defaults-extra-file=~/.my.kassenadmin.cnf --local-infile -hlocalhost -ukassenadmin -e "source $SCRIPT_DIR/../DB_Dump_kasse_mit_kompliziertester_Rechnung_Nr._57874.sql" kasse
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
