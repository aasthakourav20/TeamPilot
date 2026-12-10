import pytest

from app.text_to_sql.sql_tool import SQLRejected, run_readonly_sql, validate_sql


@pytest.mark.parametrize("sql", [
    "DELETE FROM employees",
    "UPDATE employees SET full_name = 'x'",
    "INSERT INTO holidays VALUES ('2030-01-01', 'x')",
    "DROP TABLE employees",
    "SELECT 1; DELETE FROM employees",
    "SELECT pg_sleep(10)",
    "WITH x AS (DELETE FROM holidays RETURNING *) SELECT * FROM x",
    "SELECT * FROM employees FOR UPDATE",
    "COPY employees TO '/tmp/x'",
    "SELECT set_config('default_transaction_read_only', 'off', false)",
])
def test_rejects_unsafe(sql):
    with pytest.raises(SQLRejected):
        validate_sql(sql)


def test_accepts_cte_and_strips_fences():
    sql = validate_sql("```sql\nWITH t AS (SELECT 1 AS a) SELECT a FROM t;\n```")
    assert sql.startswith("WITH") and not sql.endswith(";")


def test_runs_select_and_limits_rows():
    r = run_readonly_sql("SELECT id, full_name FROM employees ORDER BY id", limit=10)
    assert r.error is None and len(r.rows) == 10 and r.truncated
    assert r.columns == ["id", "full_name"]
    assert "note" in r.for_llm()


def test_bad_column_gives_hint_for_self_fix():
    r = run_readonly_sql("SELECT name FROM employees")
    assert r.error and "name" in r.error
    assert "full_name" in r.hint           # the hint lists the real columns


def test_documents_not_visible_to_readonly_role():
    r = run_readonly_sql("SELECT * FROM documents")
    assert r.error and "permission denied" in r.error


def test_timeout():
    r = run_readonly_sql("SELECT count(*) FROM generate_series(1, 300000000)")
    assert r.error and "too long" in r.error


def test_json_types():
    r = run_readonly_sql("SELECT days, start_date, applied_at FROM leave_requests LIMIT 1")
    row = r.rows[0]
    assert isinstance(row["days"], (int, float)) and isinstance(row["start_date"], str)
