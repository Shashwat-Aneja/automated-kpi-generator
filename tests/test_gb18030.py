import io

import pytest
import kpi_generator as m


def test_chinese_export(tmp_path):
    import hashlib
    path = tmp_path / "data.csv"
    data = "编号,项目\n1,北京😀\n".encode("gb18030")
    path.write_bytes(data)
    result = m.load_transactions(path, encoding="gb18030", max_bytes=len(data),
                      expected_sha256=hashlib.sha256(data).hexdigest())
    assert result["项目"][0] == "北京😀"
    with pytest.raises(ValueError, match="byte limit"):
        m.load_transactions(path, encoding="gb18030", max_bytes=len(data)-1)


def test_incomplete_character():
    with pytest.raises(ValueError):
        m.load_transactions(io.BytesIO(b"a,b\n1,\x810\x81"), encoding="gb18030")
