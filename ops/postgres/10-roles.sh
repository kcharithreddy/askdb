#!/bin/bash
# Creates the demo target database and a SELECT-only role used by AskDB.
set -euo pipefail
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" <<SQL
CREATE DATABASE demo;
CREATE ROLE askdb_reader LOGIN PASSWORD '${ASKDB_READER_PASSWORD:-reader}';
SQL
