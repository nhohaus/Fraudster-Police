from fraudster.pipeline import SQL_DIR, statements


def test_statement_split_ignores_comment_chunks():
    sql = "-- header;\nCREATE TABLE a (x Int8);\n\n-- note\nINSERT INTO a VALUES (1);\n-- trailing comment\n"
    out = statements(sql)
    assert len(out) == 2
    assert out[0].endswith("CREATE TABLE a (x Int8)")


def test_sql_files_parse_into_statements():
    files = sorted(SQL_DIR.glob("*.sql"))
    assert [f.stem[:2] for f in files] == ["00", "10", "20", "30"]
    for f in files:
        assert statements(f.read_text()), f.name


def test_rules_carry_no_practice_constants():
    """The Final is another company: years, approval limits, policy bands, payment weekdays and payee names must
    come from the `params` table (00_views.sql), not from literals in the rules."""
    import re
    for f in sorted(SQL_DIR.glob("*.sql"))[1:]:  # 00_views.sql derives the parameters
        code = "\n".join(line.split("--")[0] for line in f.read_text().splitlines())
        assert not re.search(r"\b20[0-9]{2}\b|\b20[0-9]{4}\b", code), f"{f.name}: year literal"
        assert "GJ-20" not in code, f"{f.name}: hard-coded entry number"
        assert not re.search(r"Tax Deposit|State Department|Treasurer", code), f"{f.name}: hard-coded payee"
        assert "[5000" not in code and "450" not in code, f"{f.name}: hard-coded threshold"
