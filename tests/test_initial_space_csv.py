from io import StringIO
import pytest
from kpi_generator import load_transactions

def test_opt_in_spaces_apply_to_headers_and_fields():
    raw='a, label\n1, "  kept"\n'
    frame=load_transactions(StringIO(raw),skip_initial_space=True)
    assert frame.columns.tolist()==['a','label'] and frame.label.tolist()==['  kept']
    assert load_transactions(StringIO(raw)).columns.tolist()==['a',' label']

def test_space_normalized_duplicate_headers_are_rejected():
    with pytest.raises(ValueError,match='duplicate'):
        load_transactions(StringIO('a, a\n1,2\n'),skip_initial_space=True)

def test_non_boolean_option_fails_before_io():
    with pytest.raises(ValueError,match='boolean'):load_transactions('missing',skip_initial_space=1)
