"""Text-to-SQL app: answers questions about HR data by running model-written SQL safely.

    schema.py    the HR schema as compact text, for the system prompt and error hints
    sql_tool.py  validate a SELECT (sqlglot) and run it as the read-only role

Used by app/tools.py (run_sql, make_chart) and app/agent.py (schema in the prompt).
It talks only to the read-only connection pool (db.ro()), never to documents or Kafka.
"""
