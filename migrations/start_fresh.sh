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
echo "*** LOAD OLD DB ***"
echo "***"
#echo "kassenadmin password:"
#mysql --local-infile -hlocalhost -ukassenadmin -p -e "source ../DB_Dump_kasse_mit_kompliziertester_Rechnung_Nr._57874.sql" kasse
mysql --defaults-extra-file=~/.my.kassenadmin.cnf --local-infile -hlocalhost -ukassenadmin -e "source $SCRIPT_DIR/../DB_Dump_kasse_mit_kompliziertester_Rechnung_Nr._57874.sql" kasse
