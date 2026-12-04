import gzip,bz2,lzma
from io import BytesIO
import pytest
from kpi_generator import load_transactions

@pytest.mark.parametrize('compression,encode',[('gzip',gzip.compress),('bz2',bz2.compress),('xz',lzma.compress)])
def test_extensionless_supplier_files_can_select_compression(tmp_path,compression,encode):
    path=tmp_path/'supplier.bin';path.write_bytes(encode(b'a,b\n1,2\n'))
    assert load_transactions(path,compression=compression).iloc[0].tolist()==[1,2]

def test_none_disables_misleading_filename_inference(tmp_path):
    path=tmp_path/'plain.gz';path.write_text('a,b\n1,2\n')
    assert load_transactions(path,compression='none').iloc[0].tolist()==[1,2]
    assert load_transactions(path,compression=None).iloc[0].tolist()==[1,2]

def test_explicit_stream_decompression_fails_without_taking_ownership():
    source=BytesIO(gzip.compress(b'a,b\n1,2\n'))
    with pytest.raises(ValueError,match='local file'):load_transactions(source,compression='gzip')
    assert source.tell()==0 and not source.closed

def test_bad_compression_fails_before_open():
    with pytest.raises(ValueError,match='compression'):load_transactions('missing.csv',compression='unknown')
