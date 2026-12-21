import zipfile

import pytest
import kpi_generator as m


def test_minimum_after_blank_lines(tmp_path):
    path = tmp_path / "feed.csv"
    path.write_text('a,b\n\n1,"two\nlines"\n')
    assert len(m.load_transactions(path, min_rows=1, max_rows=1)) == 1
    with pytest.raises(ValueError, match="minimum row"):
        m.load_transactions(path, min_rows=2)
    assert m.main([str(path), "--min-rows", "2"]) == 1


@pytest.mark.parametrize("minimum", [True, -1, 1.5, 3])
def test_bad_minimum_before_io(minimum):
    with pytest.raises(ValueError, match="min_rows"):
        m.load_transactions("missing.csv", min_rows=minimum, max_rows=2)
