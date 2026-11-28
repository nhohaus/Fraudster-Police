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
