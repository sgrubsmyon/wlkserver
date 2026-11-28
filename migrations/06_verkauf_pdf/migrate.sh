#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(dirname "${BASH_SOURCE[0]}")"

echo "Backing up database..."
#echo "kassenadmin password:"
#mysqldump -u kassenadmin -p kasse > "$SCRIPT_DIR/backup_before_verkauf_pdf.sql"
mysqldump --defaults-extra-file=~/.my.kassenadmin.cnf -u kassenadmin kasse > "$SCRIPT_DIR/backup_before_verkauf_pdf.sql"

echo ""
echo "Creating the verkauf_pdf token table..."
#echo "kassenadmin password:"
#mysql -u kassenadmin -p kasse < "$SCRIPT_DIR/verkauf_pdf.sql"
mysql --defaults-extra-file=~/.my.kassenadmin.cnf -u kassenadmin kasse < "$SCRIPT_DIR/verkauf_pdf.sql"

echo ""
echo "Migration complete."
