#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(dirname "${BASH_SOURCE[0]}")"

echo "Backing up database..."
mysqldump --defaults-extra-file=~/.my.kassenadmin.cnf -u kassenadmin kasse > "$SCRIPT_DIR/backup_before_artikel_kommentare.sql"

echo ""
echo "Adding kommentare column to artikel..."
mysql --defaults-extra-file=~/.my.kassenadmin.cnf -u kassenadmin kasse < "$SCRIPT_DIR/artikel_kommentare.sql"

# The training sandbox uses the same schema; skip it when it is absent.
if mysql --defaults-extra-file=~/.my.kassenadmin.cnf -u kassenadmin -N -e \
    "SELECT 1 FROM information_schema.SCHEMATA WHERE SCHEMA_NAME = 'kasse_training' LIMIT 1" | grep -q 1; then
    echo ""
    echo "Applying the same column to kasse_training..."
    mysql --defaults-extra-file=~/.my.kassenadmin.cnf -u kassenadmin kasse_training < "$SCRIPT_DIR/artikel_kommentare.sql"
fi

echo ""
echo "Migration complete."
