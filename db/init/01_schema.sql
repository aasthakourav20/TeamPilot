-- TeamPilot schema: HR tables + document store (pgvector)
-- Runs once, as the database owner, when the Postgres volume is first created.

CREATE EXTENSION IF NOT EXISTS vector;

-- ---------------------------------------------------------------------------
-- HR tables
-- ---------------------------------------------------------------------------

CREATE TABLE departments (
    id          SERIAL PRIMARY KEY,
    code        TEXT NOT NULL UNIQUE,          -- ENG, SAL, ...
    name        TEXT NOT NULL UNIQUE,
    head_id     INT                            -- FK added after employees exists
);

CREATE TABLE employees (
    id              SERIAL PRIMARY KEY,
    emp_code        TEXT NOT NULL UNIQUE,      -- TP0001
    full_name       TEXT NOT NULL,
    email           TEXT NOT NULL UNIQUE,
    gender          TEXT NOT NULL CHECK (gender IN ('F', 'M')),
    job_title       TEXT NOT NULL,
    department_id   INT  NOT NULL REFERENCES departments(id),
    manager_id      INT  REFERENCES employees(id),   -- NULL only for the CEO
    hire_date       DATE NOT NULL,
    location        TEXT NOT NULL,
    is_active       BOOLEAN NOT NULL DEFAULT TRUE
);
CREATE INDEX employees_manager_idx    ON employees(manager_id);
CREATE INDEX employees_department_idx ON employees(department_id);

ALTER TABLE departments
    ADD CONSTRAINT departments_head_fk FOREIGN KEY (head_id) REFERENCES employees(id);

CREATE TABLE leave_types (
    id                  SERIAL PRIMARY KEY,
    code                TEXT NOT NULL UNIQUE,  -- CL, SL, EL, ...
    name                TEXT NOT NULL,
    annual_quota        NUMERIC(5,1),          -- NULL = no fixed quota (e.g. unpaid)
    max_carry_forward   NUMERIC(5,1) NOT NULL DEFAULT 0,
    max_consecutive_days NUMERIC(5,1),         -- NULL = no limit
    is_paid             BOOLEAN NOT NULL DEFAULT TRUE,
    description         TEXT
);

CREATE TABLE leave_balances (
    employee_id     INT NOT NULL REFERENCES employees(id),
    leave_type_id   INT NOT NULL REFERENCES leave_types(id),
    year            INT NOT NULL,
    allotted        NUMERIC(5,1) NOT NULL,     -- quota for the year (pro-rated for joiners)
    carried_forward NUMERIC(5,1) NOT NULL DEFAULT 0,
    used            NUMERIC(5,1) NOT NULL DEFAULT 0,   -- approved days taken/booked
    PRIMARY KEY (employee_id, leave_type_id, year)
);

CREATE TABLE leave_requests (
    id              SERIAL PRIMARY KEY,
    employee_id     INT  NOT NULL REFERENCES employees(id),
    leave_type_id   INT  NOT NULL REFERENCES leave_types(id),
    start_date      DATE NOT NULL,
    end_date        DATE NOT NULL,
    days            NUMERIC(5,1) NOT NULL,     -- working days (weekends/holidays excluded)
    reason          TEXT,
    status          TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'approved', 'rejected', 'cancelled')),
    approver_id     INT  REFERENCES employees(id),    -- the manager who must decide
    applied_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_at      TIMESTAMPTZ,
    decision_note   TEXT,
    CHECK (end_date >= start_date)
);
CREATE INDEX leave_requests_emp_idx      ON leave_requests(employee_id);
CREATE INDEX leave_requests_approver_idx ON leave_requests(approver_id, status);
CREATE INDEX leave_requests_dates_idx    ON leave_requests(start_date, end_date);

CREATE TABLE attendance (
    employee_id     INT  NOT NULL REFERENCES employees(id),
    date            DATE NOT NULL,
    status          TEXT NOT NULL
                    CHECK (status IN ('present', 'wfh', 'absent', 'on_leave', 'half_day')),
    check_in        TIME,
    check_out       TIME,
    leave_request_id INT REFERENCES leave_requests(id),
    PRIMARY KEY (employee_id, date)
);
CREATE INDEX attendance_date_idx ON attendance(date);

CREATE TABLE holidays (
    date    DATE PRIMARY KEY,
    name    TEXT NOT NULL
);

-- Convenience view: balance with pending days and what's still available.
CREATE VIEW leave_balance_summary AS
SELECT
    b.employee_id,
    e.full_name,
    b.year,
    lt.code            AS leave_type_code,
    lt.name            AS leave_type,
    b.allotted,
    b.carried_forward,
    b.used,
    b.allotted + b.carried_forward - b.used                         AS remaining,  -- before pending requests
    COALESCE(p.pending_days, 0)                                     AS pending,
    b.allotted + b.carried_forward - b.used - COALESCE(p.pending_days, 0) AS available  -- after pending
FROM leave_balances b
JOIN employees   e  ON e.id  = b.employee_id
JOIN leave_types lt ON lt.id = b.leave_type_id
LEFT JOIN (
    SELECT employee_id, leave_type_id, EXTRACT(YEAR FROM start_date)::INT AS year,
           SUM(days) AS pending_days
    FROM leave_requests
    WHERE status = 'pending'
    GROUP BY 1, 2, 3
) p ON p.employee_id = b.employee_id AND p.leave_type_id = b.leave_type_id AND p.year = b.year;

-- ---------------------------------------------------------------------------
-- Documents (RAG) — filled by the Kafka worker in stage 2b
-- ---------------------------------------------------------------------------

CREATE TABLE documents (
    id           SERIAL PRIMARY KEY,
    filename     TEXT NOT NULL,
    title        TEXT NOT NULL,
    mime_type    TEXT,
    storage_path TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'uploaded'
                 CHECK (status IN ('uploaded', 'processing', 'ready', 'failed')),
    error        TEXT,
    num_chunks   INT,
    uploaded_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    processed_at TIMESTAMPTZ
);

CREATE TABLE document_chunks (
    id           BIGSERIAL PRIMARY KEY,
    document_id  INT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    chunk_index  INT NOT NULL,
    page         INT,
    section      TEXT,
    content      TEXT NOT NULL,
    embedding    vector(768) NOT NULL,          -- nomic-embed-text
    UNIQUE (document_id, chunk_index)
);
CREATE INDEX document_chunks_embedding_idx
    ON document_chunks USING hnsw (embedding vector_cosine_ops);

-- ---------------------------------------------------------------------------
-- Agent actions (human-in-the-loop) — used in stage 2
-- ---------------------------------------------------------------------------

CREATE TABLE pending_actions (
    id              UUID PRIMARY KEY,
    action_type     TEXT NOT NULL CHECK (action_type IN ('approve_leave', 'reject_leave')),
    leave_request_id INT NOT NULL REFERENCES leave_requests(id),
    manager_id      INT NOT NULL REFERENCES employees(id),
    note            TEXT,
    status          TEXT NOT NULL DEFAULT 'proposed'
                    CHECK (status IN ('proposed', 'confirmed', 'dismissed', 'expired')),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_at     TIMESTAMPTZ
);
