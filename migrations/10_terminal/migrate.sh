#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(dirname "${BASH_SOURCE[0]}")"

echo "Backing up database..."
mysqldump --defaults-extra-file=~/.my.kassenadmin.cnf -u kassenadmin kasse > "$SCRIPT_DIR/backup_before_terminal.sql"

echo ""
echo "Creating the terminal table and its foreign keys..."
mysql --defaults-extra-file=~/.my.kassenadmin.cnf -u kassenadmin kasse < "$SCRIPT_DIR/terminal.sql"

# The training sandbox uses the same schema; skip it when it is absent.
if mysql --defaults-extra-file=~/.my.kassenadmin.cnf -u kassenadmin -N -e \
    "SELECT 1 FROM information_schema.SCHEMATA WHERE SCHEMA_NAME = 'kasse_training' LIMIT 1" | grep -q 1; then
    echo ""
    echo "Applying the same changes to kasse_training..."
    mysql --defaults-extra-file=~/.my.kassenadmin.cnf -u kassenadmin kasse_training < "$SCRIPT_DIR/terminal.sql"
fi

echo ""
echo "Migration complete."
