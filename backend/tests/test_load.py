from fraudster.load import parse_record_csv, table_for


def test_parse_record_csv_with_metadata_block():
    text = 'Record,Staff directory\nSource,"Anron"\n\nPerson ID,Name\np-1,Ann\np-2,Bob\n'
    meta, header, body = parse_record_csv(text)
    assert meta == {"Record": "Staff directory", "Source": "Anron"}
    assert header == ["Person ID", "Name"]
    assert body == [["p-1", "Ann"], ["p-2", "Bob"]]


def test_parse_plain_csv():
    meta, header, body = parse_record_csv("path,kind\na.csv,x\n")
    assert meta == {} and header == ["path", "kind"] and body == [["a.csv", "x"]]


def test_table_names():
    assert table_for("company/staff-directory.csv") == "rec_company_staff_directory"
    assert table_for("trial_balance/2025-08.csv") == "rec_trial_balance"
