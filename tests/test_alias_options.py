import io

import pytest
import kpi_generator as m


@pytest.mark.parametrize("options", [
    {"id_column": "missing"},
    {"id_column": "id", "input_columns": ["amount"]},
    {"id_column": "id", "column_map": {"id": "ref"}},
])
def test_unavailable_id_rejected_before_pandas(monkeypatch, options):
    source = io.StringIO("id,amount\n001,7\n")
    monkeypatch.setattr(m.pd, "read_csv", lambda *a, **kw: pytest.fail("unusable ledger"))
    with pytest.raises(ValueError, match="Ledger ID column"):
        m.load_transactions(source, **options)
    assert source.tell() == 0


def test_id_checked_after_transform_projection_and_alias():
    frame = m.load_transactions(io.StringIO(" ID ,extra\n001,7\n"), strip_headers=True,
                     input_columns=["ID"], column_map={"ID": "ref"}, id_column="ref")
    assert frame["ref"].tolist() == ["001"]
