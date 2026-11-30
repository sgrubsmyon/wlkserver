#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(dirname "${BASH_SOURCE[0]}")"

echo "Backing up database..."
mysqldump --defaults-extra-file=~/.my.kassenadmin.cnf -u kassenadmin kasse > "$SCRIPT_DIR/backup_before_beleg_nr.sql"

echo ""
echo "Renaming rechnungs_nr to beleg_nr..."
mysql --defaults-extra-file=~/.my.kassenadmin.cnf -u kassenadmin kasse < "$SCRIPT_DIR/beleg_nr.sql"

# The training sandbox uses the same schema; skip it when it is absent or was
# already renamed (e.g. on a repeated run).
if mysql --defaults-extra-file=~/.my.kassenadmin.cnf -u kassenadmin -N -e \
    "SELECT 1 FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = 'kasse_training' AND COLUMN_NAME = 'rechnungs_nr' LIMIT 1" | grep -q 1; then
    echo ""
    echo "Applying the same rename to kasse_training..."
    mysql --defaults-extra-file=~/.my.kassenadmin.cnf -u kassenadmin kasse_training < "$SCRIPT_DIR/beleg_nr.sql"
fi

echo ""
echo "Migration complete."
