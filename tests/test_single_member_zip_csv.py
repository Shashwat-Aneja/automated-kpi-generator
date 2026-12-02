import hashlib
import zipfile
import pytest
from kpi_generator import load_transactions

def test_zip_csv_is_validated_and_bounded_after_decompression(tmp_path):
    path=tmp_path/'input.ZIP';raw=b'a,b\n1,2\n'
    with zipfile.ZipFile(path,'w',compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr('nested/',b'');z.writestr('nested/data.csv',raw)
    frame=load_transactions(path,max_bytes=len(raw),expected_sha256=hashlib.sha256(raw).hexdigest())
    assert frame.iloc[0].tolist()==[1,2] and not (tmp_path/'nested').exists()
    with pytest.raises(ValueError,match='byte limit'):load_transactions(path,max_bytes=len(raw)-1)

@pytest.mark.parametrize('members',[[],['a.csv','b.csv']])
def test_zip_requires_one_data_member(tmp_path,members):
    path=tmp_path/'data.zip'
    with zipfile.ZipFile(path,'w') as z:
        for name in members:z.writestr(name,'a,b\n1,2\n')
    with pytest.raises(ValueError,match='exactly one'):load_transactions(path)

def test_zip_duplicate_headers_and_corruption_are_controlled(tmp_path):
    path=tmp_path/'data.zip'
    with zipfile.ZipFile(path,'w') as z:z.writestr('data.csv','a,a\n1,2\n')
    with pytest.raises(ValueError,match='unique'):load_transactions(path)
    path.write_bytes(b'not a ZIP')
    with pytest.raises(ValueError,match='ZIP'):load_transactions(path)
