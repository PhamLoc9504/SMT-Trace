-- OLTP source tables. Runs once, when the OLTP volume is empty.
-- Convention: application-supplied UUIDv5 id, unique business code, 5 audit columns.
-- No FOREIGN KEY constraints and no triggers (see .claude/docs/data-model.md).
-- Business times: *_local = naive UTC+8 plant time, *_utc = naive UTC.

CREATE TABLE mes_production (
    id                 UUID PRIMARY KEY,
    board_code         TEXT NOT NULL UNIQUE,
    work_order_code    TEXT NOT NULL,
    line_code          TEXT NOT NULL,
    product_code       TEXT NOT NULL,
    recipe_id          UUID NOT NULL,
    material_batch_id  UUID NOT NULL,
    reflow_start_local TIMESTAMP NOT NULL,
    create_date        TIMESTAMPTZ NOT NULL DEFAULT now(),
    create_by          TEXT,
    update_date        TIMESTAMPTZ,
    update_by          TEXT,
    is_delete          BOOLEAN DEFAULT false
);

CREATE TABLE erp_material_batch (
    id                    UUID PRIMARY KEY,
    batch_code            TEXT NOT NULL UNIQUE,
    material_type         TEXT NOT NULL,
    supplier              TEXT,
    status                TEXT NOT NULL,
    received_at_utc       TIMESTAMP NOT NULL,
    status_changed_at_utc TIMESTAMP NOT NULL,
    create_date           TIMESTAMPTZ NOT NULL DEFAULT now(),
    create_by             TEXT,
    update_date           TIMESTAMPTZ,
    update_by             TEXT,
    is_delete             BOOLEAN DEFAULT false
);

CREATE TABLE qc_inspection (
    id                 UUID PRIMARY KEY,
    inspection_code    TEXT NOT NULL UNIQUE,
    board_id           UUID NOT NULL,
    result             TEXT NOT NULL,
    defect_code        TEXT,
    void_pct           NUMERIC(5, 2),
    inspected_at_local TIMESTAMP NOT NULL,
    received_at_local  TIMESTAMP NOT NULL,
    create_date        TIMESTAMPTZ NOT NULL DEFAULT now(),
    create_by          TEXT,
    update_date        TIMESTAMPTZ,
    update_by          TEXT,
    is_delete          BOOLEAN DEFAULT false
);

CREATE TABLE recipe (
    id                    UUID PRIMARY KEY,
    recipe_code           TEXT NOT NULL UNIQUE,
    line_code             TEXT NOT NULL,
    product_code          TEXT NOT NULL,
    recipe_version        INT NOT NULL,
    peak_setpoint_c       NUMERIC(6, 2) NOT NULL,
    soak_setpoint_c       NUMERIC(6, 2) NOT NULL,
    conveyor_speed_cm_min NUMERIC(6, 2) NOT NULL,
    changed_by            TEXT,
    effective_at_utc      TIMESTAMP NOT NULL,
    create_date           TIMESTAMPTZ NOT NULL DEFAULT now(),
    create_by             TEXT,
    update_date           TIMESTAMPTZ,
    update_by             TEXT,
    is_delete             BOOLEAN DEFAULT false
);

CREATE TABLE maintenance_log (
    id               UUID PRIMARY KEY,
    maintenance_code TEXT NOT NULL UNIQUE,
    line_code        TEXT NOT NULL,
    equipment_code   TEXT NOT NULL,
    event_type       TEXT NOT NULL,
    description      TEXT,
    started_at_utc   TIMESTAMP NOT NULL,
    ended_at_utc     TIMESTAMP,
    recorded_at_utc  TIMESTAMP NOT NULL,
    create_date      TIMESTAMPTZ NOT NULL DEFAULT now(),
    create_by        TEXT,
    update_date      TIMESTAMPTZ,
    update_by        TEXT,
    is_delete        BOOLEAN DEFAULT false
);

-- Debezium needs the full old row on UPDATE (pgoutput).
ALTER TABLE mes_production     REPLICA IDENTITY FULL;
ALTER TABLE erp_material_batch REPLICA IDENTITY FULL;
ALTER TABLE qc_inspection      REPLICA IDENTITY FULL;
ALTER TABLE recipe             REPLICA IDENTITY FULL;
ALTER TABLE maintenance_log    REPLICA IDENTITY FULL;
