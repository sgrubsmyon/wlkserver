#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(dirname "${BASH_SOURCE[0]}")"

echo "Backing up database..."
mysqldump --defaults-extra-file=~/.my.kassenadmin.cnf -u kassenadmin kasse > "$SCRIPT_DIR/backup_before_einheiten_g_ml.sql"

echo ""
echo "Converting kg/l to g/ml..."
mysql --defaults-extra-file=~/.my.kassenadmin.cnf -u kassenadmin kasse < "$SCRIPT_DIR/einheiten_g_ml.sql"

# The training sandbox uses the same schema; skip it when it is absent.
if mysql --defaults-extra-file=~/.my.kassenadmin.cnf -u kassenadmin -N -e \
    "SELECT 1 FROM information_schema.SCHEMATA WHERE SCHEMA_NAME = 'kasse_training' LIMIT 1" | grep -q 1; then
    echo ""
    echo "Applying the same conversion to kasse_training..."
    mysql --defaults-extra-file=~/.my.kassenadmin.cnf -u kassenadmin kasse_training < "$SCRIPT_DIR/einheiten_g_ml.sql"
fi

echo ""
echo "Done. The Java POS still expects kg/l - only run this once the old cash register is out of use."
