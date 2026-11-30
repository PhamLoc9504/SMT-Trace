#!/bin/sh
# Runs once, when the DWH volume is empty.
set -eu

psql -v ON_ERROR_STOP=1 -v airflow_password="$AIRFLOW_DB_PASSWORD" \
    --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
CREATE ROLE airflow LOGIN PASSWORD :'airflow_password';
CREATE DATABASE airflow OWNER airflow;

CREATE SCHEMA bronze;
CREATE SCHEMA silver;
CREATE SCHEMA gold;
SQL
