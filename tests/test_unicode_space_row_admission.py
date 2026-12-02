from io import StringIO
import pytest
from kpi_generator import load_transactions

@pytest.mark.parametrize('space',['\u00a0','\u2003','\u3000'])
def test_unicode_space_data_counts_before_malformed_tail(space):
    with pytest.raises(ValueError,match='row limit'):
        load_transactions(StringIO('label\n'+space+'\n'+space+'\n"unfinished'),max_rows=1)

def test_ascii_physical_blank_lines_do_not_consume_row_budget():
    frame=load_transactions(StringIO('label\n \t\nvalue\n'),max_rows=1)
    assert frame.label.tolist()==['value']
