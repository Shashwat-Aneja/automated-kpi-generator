from io import StringIO
import pytest
import kpi_generator as m

def test_trimming_precedes_alias_mapping_and_literal_identifier_conversion():
    frame=m.load_transactions(StringIO(' supplier_id , value \n001,1\nNA,2\n'),strip_headers=True,column_map={'supplier_id':'id'},id_column="id")
    assert frame.columns.tolist()==['id','value'] and frame.id.tolist()==["001","NA"]

def test_trim_collisions_fail_instead_of_pandas_mangling_names():
    with pytest.raises(ValueError,match='duplicate'):m.load_transactions(StringIO('a, a \n1,2\n'),strip_headers=True)

def test_default_retains_literal_names():
    assert m.load_transactions(StringIO(' a ,b\n1,2\n')).columns.tolist()==[' a ','b']

def test_invalid_flag_fails_before_source_open():
    with pytest.raises(ValueError,match='strip_headers'):m.load_transactions('missing.csv',strip_headers='yes')

def test_cli_exposes_supplier_header_option(capsys):
    with pytest.raises(SystemExit) as exc:m.main(['--help'])
    assert exc.value.code==0 and '--strip-headers' in capsys.readouterr().out


@pytest.mark.parametrize('url',['https://example.invalid/input.csv','s3://example/input.csv'])
def test_header_stripping_rejects_uninspectable_urls_before_network(url,monkeypatch):
    monkeypatch.setattr(m.pd,'read_csv',lambda *a,**kw:pytest.fail('must reject before pandas network I/O'))
    with pytest.raises(ValueError,match='local path or seekable'):m.load_transactions(url,strip_headers=True)
