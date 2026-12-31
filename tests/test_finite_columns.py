import io

import pytest
import kpi_generator as m


@pytest.mark.parametrize("bad", ["inf", "-inf", "NaN", "True", "1e999", "oops", " "])
def test_bad_value(bad):
    with pytest.raises(ValueError, match="finite"):
        m.load_transactions(io.StringIO(f"a,b\n{bad},0\n"), finite_columns=["a"])


def test_mapping_preserves_text(tmp_path):
    path = tmp_path / "data.csv"
    path.write_text("a,b\n001,inf\n")
    data = m.load_transactions(path, column_map={"a": "value"}, finite_columns=["value"], text_columns=["value"])
    assert data["value"][0] == "001"
    assert m.main([str(path), "--finite-column", "b"]) == 1


def test_finite_check_uses_original_ledger_id_not_internal_prefix():
    data = m.load_transactions(io.StringIO("ref,value\n001,2\n002,3\n"),
                               column_map={"ref": "id"}, id_column="id", finite_columns=["id"])
    assert data["id"].tolist() == ["001", "002"]


def test_finite_check_rejects_nonnumeric_ledger_id():
    with pytest.raises(ValueError, match="finite number"):
        m.load_transactions(io.StringIO("id,value\nABC,2\n"),
                            id_column="id", finite_columns=["id"])
