from contextlib import contextmanager, ExitStack
import stat
import hashlib
import hmac
import zipfile
import zlib
import gzip
import bz2
import lzma
import codecs
import unicodedata
import io
import argparse
import csv
from numbers import Number
import math
import json
import os
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd


REQUIRED_COLUMNS = {"date", "amount", "type"}
SUPPORTED_TYPES = {"revenue", "expense"}


def _parse_transaction_dates(values):
    """Parse each date independently so date-only and timestamp strings can coexist."""
    if values.map(lambda value: isinstance(value, Number)).any():
        raise ValueError("Transaction dates must be calendar dates, not numeric epoch offsets.")
    return values.map(lambda value: pd.to_datetime(value, errors="coerce"))


def validate_transactions(df):
    """Return a validated copy with normalized transaction types and numeric amounts."""
    if not isinstance(df, pd.DataFrame) or df.columns.duplicated().any():
        raise ValueError("Transactions require a DataFrame with unique column names.")
    missing = REQUIRED_COLUMNS.difference(df.columns)
    if missing:
        raise ValueError("CSV missing required columns: " + ", ".join(sorted(missing)))
    if df.empty:
        raise ValueError("CSV contains no transaction rows.")

    cleaned = df.copy()
    cleaned["type"] = cleaned["type"].astype("string").str.strip().str.lower()
    if cleaned["amount"].map(lambda value: isinstance(value, (bool, np.bool_))).any():
        raise ValueError("Transaction amounts must be numeric, not booleans.")
    if pd.api.types.is_complex_dtype(cleaned["amount"]):
        raise ValueError("Transaction amounts must be real numbers.")
    cleaned["amount"] = pd.to_numeric(cleaned["amount"], errors="coerce")
    if pd.api.types.is_complex_dtype(cleaned["amount"]):
        raise ValueError("Transaction amounts must be real numbers.")

    parsed_dates = _parse_transaction_dates(cleaned["date"])
    if parsed_dates.isna().any():
        raise ValueError("Transaction dates must be valid dates.")

    if cleaned["type"].isna().any() or (cleaned["type"] == "").any():
        raise ValueError("Transaction type cannot be empty.")
    unsupported = sorted(set(cleaned["type"].dropna()) - SUPPORTED_TYPES)
    if unsupported:
        raise ValueError("Unsupported transaction type(s): " + ", ".join(unsupported))
    if cleaned["amount"].isna().any():
        raise ValueError("Transaction amounts must be numeric.")
    if not cleaned["amount"].map(lambda amount: math.isfinite(float(amount))).all():
        raise ValueError("Transaction amounts must be finite numbers.")
    if cleaned["date"].isna().any() or (cleaned["date"].astype("string").str.strip() == "").any():
        raise ValueError("Transaction dates cannot be empty.")

    return cleaned


def filter_transactions_by_period(df, start_date=None, end_date=None):
    """Filter validated transactions by inclusive calendar dates."""
    cleaned = validate_transactions(df)
    parsed_dates = _parse_transaction_dates(cleaned["date"])
    # Compare calendar dates rather than Timestamp objects so mixed timezone
    # offsets do not trigger tz-aware versus tz-naive comparison errors.
    dates = parsed_dates.map(lambda value: value.date())
    try:
        start = pd.Timestamp(start_date).date() if start_date is not None else None
        end = pd.Timestamp(end_date).date() if end_date is not None else None
    except (TypeError, ValueError) as exc:
        raise ValueError("Date filters must be valid dates in YYYY-MM-DD format.") from exc

    if (start_date is not None and pd.isna(start)) or (end_date is not None and pd.isna(end)):
        raise ValueError("Date filters must be valid dates in YYYY-MM-DD format.")
    if start is not None and end is not None and start > end:
        raise ValueError("Start date must be on or before end date.")

    mask = pd.Series(True, index=cleaned.index)
    if start is not None:
        mask &= dates >= start
    if end is not None:
        mask &= dates <= end
    filtered = cleaned.loc[mask].copy()
    if filtered.empty:
        raise ValueError("No transactions found within the selected date range.")
    return filtered


def calculate_kpis(df, print_report=True):
    """Calculate KPIs, print a human-readable report, and return reusable metrics."""
    df = validate_transactions(df)
    revenue_transactions = df.loc[df["type"] == "revenue", "amount"]
    expense_transactions = df.loc[df["type"] == "expense", "amount"]
    # Convert before summing to avoid silent int64 wraparound in pandas sums.
    try:
        revenue = math.fsum(float(value) for value in revenue_transactions)
        expenses = math.fsum(float(value) for value in expense_transactions)
    except OverflowError as exc:
        raise ValueError("KPI totals exceed the supported numeric range.") from exc
    profit = revenue - expenses
    average_revenue_transaction = (
        revenue / len(revenue_transactions) if len(revenue_transactions) else 0
    )
    average_expense_transaction = (
        expenses / len(expense_transactions) if len(expense_transactions) else 0
    )
    profit_margin = (profit / revenue * 100) if revenue > 0 else 0
    expense_ratio = (expenses / revenue * 100) if revenue > 0 else 0
    if not all(math.isfinite(value) for value in (
        revenue, expenses, profit, profit_margin, expense_ratio,
        average_revenue_transaction, average_expense_transaction,
    )):
        raise ValueError("KPI totals exceed the supported numeric range.")
    transaction_dates = _parse_transaction_dates(df["date"])
    # Mixed UTC offsets cannot be ordered directly; report local calendar dates.
    calendar_dates = transaction_dates.map(lambda timestamp: timestamp.date())

    summary = {
        "total_revenue": float(revenue),
        "total_expenses": float(expenses),
        "profit": float(profit),
        "ratios_available": revenue > 0,
        "profit_margin": float(profit_margin),
        "expense_ratio": float(expense_ratio),
        "transaction_count": int(len(df)),
        "revenue_transaction_count": int(len(revenue_transactions)),
        "expense_transaction_count": int(len(expense_transactions)),
        "average_revenue_transaction": float(average_revenue_transaction),
        "average_expense_transaction": float(average_expense_transaction),
        "period_start": calendar_dates.min().isoformat(),
        "period_end": calendar_dates.max().isoformat(),
    }

    if print_report:
        print("\n===== KPI Report =====")
        print(f"Total Revenue      : ₹{revenue}")
        print(f"Total Expenses     : ₹{expenses}")
        print(f"Profit             : ₹{profit}")
        print("Profit Margin      : " + (f"{profit_margin:.2f}%" if revenue > 0 else "N/A"))
        print("Expense Ratio      : " + (f"{expense_ratio:.2f}%" if revenue > 0 else "N/A"))
        print(f"Transactions       : {len(df)}")
        print(f"Average Revenue Tx : ₹{average_revenue_transaction:.2f}")
        print(f"Average Expense Tx : ₹{average_expense_transaction:.2f}")
        print(f"Reporting Period   : {summary['period_start']} to {summary['period_end']}")
        print("Growth Rate        : N/A (single period)")
        print("======================\n")
    return summary


def monthly_kpis(df):
    cleaned = validate_transactions(df)
    months = _parse_transaction_dates(cleaned["date"]).map(lambda value: value.strftime("%Y-%m"))
    return [{"month": month, **calculate_kpis(group, print_report=False)} for month, group in cleaned.groupby(months, sort=True)]


def period_kpis(df, frequency):
    if frequency not in {"month", "quarter", "year"}:
        raise ValueError("Reporting frequency must be month, quarter, or year.")
    cleaned = validate_transactions(df)
    dates = _parse_transaction_dates(cleaned["date"])
    if frequency == "month":
        labels = dates.map(lambda date: date.strftime("%Y-%m"))
    elif frequency == "quarter":
        labels = dates.map(lambda date: f"{date.year:04d}-Q{(date.month - 1) // 3 + 1}")
    else:
        labels = dates.map(lambda date: f"{date.year:04d}")
    return [{"period": label, **calculate_kpis(group, print_report=False)} for label, group in cleaned.groupby(labels, sort=True)]


def export_json(summary, output_path):
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=output_path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(summary, handle, allow_nan=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, output_path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def compare_periods(current, previous):
    comparison = {}
    for metric in ("total_revenue", "total_expenses", "profit"):
        current_value, previous_value = current[metric], previous[metric]
        delta = current_value - previous_value
        growth = delta / previous_value * 100 if previous_value > 0 else None
        if not math.isfinite(delta) or (growth is not None and not math.isfinite(growth)):
            raise ValueError("Period comparison exceeds the supported numeric range.")
        comparison[metric] = {"change": delta, "growth_percent": growth}
    return comparison


def _validate_record_width(lines, headers, max_rows, delimiter=",", skip_initial_space=False, quotechar=chr(34), max_record_chars=None, max_field_chars=None, escapechar=None, max_records=None, require_record_terminator=False, expected_records=None, reject_blank_records=False, single_line_records=False, reject_bare_quotes=False):
    # Count syntax, not field contents: csv.reader imposes a process-global
    # field-size limit that must continue to apply only to the header.
    state = "start"
    escaped = False
    fields = 1
    count = 0
    source_records = 0
    nonblank = False
    skip_lf = False
    record_chars = 0
    field_chars = 0
    def finish(terminated=False):
        nonlocal count, source_records
        if require_record_terminator and record_chars and not terminated:
            raise ValueError("CSV data records must end with a record terminator.")
        if terminated or record_chars:
            source_records += 1
            if reject_blank_records and not nonblank:
                raise ValueError(f"Blank CSV source record {source_records} is not allowed.")
        if nonblank:
            if fields != len(headers):
                raise ValueError(
                    "CSV data records must have the same number of fields as the header. "
                    f"Source record {source_records} has {fields} field(s), expected {len(headers)}."
                )
            count += 1
    for line in lines:
        for char in line:
            if skip_lf:
                skip_lf = False
                if char == "\n":
                    continue
            # After skipping the LF of a CRLF pair, even a blank line
            # starts a new record. Do not scan an unbounded excess row.
            if record_chars == 0:
                if expected_records is not None and source_records >= expected_records:
                    raise ValueError("CSV exceeds the expected record count.")
                if max_records is not None and source_records >= max_records:
                    raise ValueError("CSV input exceeds the configured source record limit.")
            if not escaped and state != "quoted" and char in "\r\n":
                finish(terminated=True)
                state, fields, nonblank = "start", 1, False
                record_chars = 0
                field_chars = 0
                skip_lf = char == "\r"
                continue
            # A whitespace-only record can still be skipped. A delimiter
            # (including a tab delimiter) always makes the row count.
            if max_rows is not None and count >= max_rows and (char == delimiter or char not in " \t"):
                raise ValueError("CSV input exceeds the configured row limit.")
            # Outside-quote terminators have already been consumed.
            if single_line_records and char in "\r\n":
                raise ValueError(f"CSV source record {source_records + 1} spans multiple lines.")
            if not escaped and state != "quoted" and char == delimiter:
                field_chars = 0
            else:
                field_chars += 1
                if max_field_chars is not None and field_chars > max_field_chars:
                    raise ValueError("CSV field exceeds the configured character limit.")
            record_chars += 1
            if max_record_chars is not None and record_chars > max_record_chars:
                raise ValueError("CSV record exceeds the configured character limit.")
            if escaped:
                escaped = False
                continue
            if escapechar is not None and char == escapechar and state != "afterquote":
                escaped = True
                nonblank = True
                if state == "start":
                    state = "unquoted"
                continue
            if reject_bare_quotes and state == "unquoted" and char == quotechar:
                raise ValueError(f"Bare quote in CSV source record {source_records + 1}, field {fields}.")
            if state == "quoted":
                if char == quotechar:
                    state = "afterquote"
                continue
            if char == delimiter or char not in " \t\r\n":
                nonblank = True
            if state == "afterquote":
                if char == quotechar:
                    state = "quoted"
                    continue
                if char != delimiter:
                    raise ValueError(f"CSV input is corrupt or incomplete at source record {source_records + 1}, field {fields}. Expected delimiter after closing quote.") from csv.Error("Expected delimiter after closing quote")
            elif state == "start":
                if skip_initial_space and char == " ":
                    continue
                if char == quotechar:
                    state = "quoted"
                    continue
            if char == delimiter:
                fields += 1
                if fields > len(headers):
                    raise ValueError(
                        "CSV data records must have the same number of fields as the header. "
                        f"Source record {source_records + 1} exceeds {len(headers)} fields."
                    )
                state = "start"
            else:
                state = "unquoted"
    if escaped:
        raise ValueError(f"CSV input is corrupt or incomplete at source record {source_records + 1}, field {fields}. Unexpected end of escaped record.") from csv.Error("Unexpected end of escaped record")
    if state == "quoted":
        raise ValueError(f"CSV input is corrupt or incomplete at source record {source_records + 1}, field {fields}. Unexpected end of quoted record.") from csv.Error("Unexpected end of quoted record")
    finish()
    if expected_records is not None and source_records != expected_records:
        raise ValueError("CSV falls short of the expected record count.")

def _admit_source_headers(headers):
    if any(not name.strip() for name in headers):
        raise ValueError("CSV column names must not be empty or whitespace-only.")
    if len(headers) != len(set(headers)):
        raise ValueError("CSV column names must be unique; duplicate headers are ambiguous.")


def _reject_duplicate_headers(csv_file, delimiter=",", encoding="utf-8", skip_initial_space=False, max_rows=None, quotechar=chr(34), max_columns=None, expected_columns=None, max_header_chars=None, max_record_chars=None, max_field_chars=None, escapechar=None, max_records=None, require_record_terminator=False, max_decoded_chars=None, expected_records=None, required_columns=None, reject_blank_records=False, single_line_records=False, reject_bare_quotes=False, allowed_columns=None, single_line_header=False, reject_controls=False):
    """Inspect original UTF-8 CSV headers without taking ownership of streams."""
    header_admitted = False
    def header_lines(source):
        # csv.reader needs physical lines even for StringIO objects whose default
        # iterator does not recognize CR-only records. Preserve quoted newlines.
        # Buffer provider reads; retain the existing character state machine so
        # CR-only records and quoted physical newlines keep identical semantics.
        decoded = 0

        def read_block(size):
            nonlocal decoded
            if max_decoded_chars is not None:
                size = min(size, max_decoded_chars - decoded + 1)
            chunk = source.read(size)
            if not isinstance(chunk, str):
                raise ValueError("CSV decoded stream must return text blocks.")
            if len(chunk) > size:
                raise ValueError("CSV decoded stream exceeded the requested block size.")
            if reject_controls:
                import re
                if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]", chunk):
                    raise ValueError("CSV contains a prohibited control character.")
            decoded += len(chunk)
            if max_decoded_chars is not None and decoded > max_decoded_chars:
                raise ValueError("CSV exceeds the decoded character limit.")
            return chunk

        chunk = ""
        offset = 0
        header_chars = 0

        def read_char():
            nonlocal chunk, offset
            if offset == len(chunk):
                size = 65536
                if max_header_chars is not None:
                    size = min(size, max_header_chars - header_chars + 1)
                chunk = read_block(size)
                offset = 0
                if not chunk:
                    return ""
            char = chunk[offset]
            offset += 1
            return char

        def count_header_char():
            nonlocal header_chars
            if not header_admitted:
                header_chars += 1
                if max_header_chars is not None and header_chars > max_header_chars:
                    raise ValueError("CSV header exceeds the configured character limit.")
        pending = ""
        first = True
        started = False
        while True:
            if header_admitted:
                # Header parsing needs physical lines; body validation accepts
                # blocks and must not retain whole data lines.
                # Preserve CR lookahead without constructing a list of code points.
                block = pending + chunk[offset:]
                chunk = ""
                while True:
                    if block:
                        if "\x00" in block:
                            raise ValueError("CSV input must not contain NUL characters.")
                        yield block
                    block = read_block(65536)
                    if not block:
                        return
            # A second request from csv.reader before header admission
            # means the first logical record spans physical lines.
            if started and single_line_header:
                raise ValueError("CSV header must fit on one physical line.")
            # Keep at most one small batch of individual characters.
            parts = []
            chars = []
            while True:
                char = pending or read_char()
                pending = ""
                if not char:
                    break
                count_header_char()
                if first:
                    first = False
                    if char == "\ufeff":
                        continue
                if char == "\x00":
                    raise ValueError("CSV headers must not contain NUL characters.")
                chars.append(char)
                if len(chars) == 4096:
                    parts.append("".join(chars))
                    chars.clear()
                if char == "\r":
                    following = read_char()
                    if following == "\n":
                        count_header_char()
                        chars.append(following)
                    else:
                        pending = following
                    break
                if char == "\n":
                    break
            if chars:
                parts.append("".join(chars))
            if not parts:
                return
            line = "".join(parts)
            del parts, chars
            if not started and not line.strip(" \t\r\n") and delimiter not in line:
                continue
            started = True
            yield line

    if isinstance(csv_file, (str, os.PathLike)):
        if not Path(csv_file).is_file():
            return
        opener = {".gz": gzip.open, ".bz2": bz2.open, ".xz": lzma.open}.get(Path(csv_file).suffix, open)
        try:
            with opener(csv_file, mode="rt", encoding=encoding, newline="") as source:
                lines = header_lines(source)
                records = csv.reader(lines, delimiter=delimiter, skipinitialspace=skip_initial_space, quotechar=quotechar, escapechar=escapechar, strict=True)
                headers = next(records, [])
                header_admitted = True
                if expected_columns is not None and headers != expected_columns:
                    raise ValueError("CSV header does not match the expected ordered source columns.")
                if max_columns is not None and len(headers) > max_columns:
                    raise ValueError("CSV input exceeds the configured column limit.")
                _admit_source_headers(headers)
                if allowed_columns is not None and not allowed_columns.issuperset(headers):
                    raise ValueError("CSV header contains a column outside the allowed source columns.")
                if required_columns is not None and set(required_columns).difference(headers):
                    raise ValueError("CSV header is missing required source columns.")
                _validate_record_width(lines, headers, max_rows, delimiter, skip_initial_space, quotechar=quotechar, max_record_chars=max_record_chars, max_field_chars=max_field_chars, escapechar=escapechar, max_records=max_records, require_record_terminator=require_record_terminator, expected_records=expected_records, reject_blank_records=reject_blank_records, single_line_records=single_line_records, reject_bare_quotes=reject_bare_quotes)
        except (gzip.BadGzipFile, EOFError, lzma.LZMAError, zlib.error, csv.Error) as exc:
            raise ValueError("CSV input is corrupt or incomplete, or its header exceeds parser limits.") from exc
    else:
        if not all(hasattr(csv_file, name) for name in ("read", "seek", "tell")) or (hasattr(csv_file, "seekable") and not csv_file.seekable()):
            raise ValueError("CSV streams must be seekable for header validation.")
        position = csv_file.tell()
        wrapper = None
        try:
            probe = csv_file.read(0)
            if not isinstance(probe, (str, bytes)) or probe or csv_file.tell() != position:
                raise ValueError("CSV stream read(0) must return empty text or bytes without advancing.")
            if isinstance(probe, bytes):
                # Minimal read/seek/tell providers can still use a bounded
                # snapshot. Direct decoding needs the binary I/O protocol.
                methods = ("readable", "writable", "seekable")
                if (not all(callable(getattr(csv_file, name, None)) for name in methods)
                        or not hasattr(csv_file, "closed") or not csv_file.readable()):
                    raise ValueError("Binary CSV streams require a readable binary IO object "
                                     "or max_bytes for a bounded snapshot.")
                wrapper = io.TextIOWrapper(csv_file, encoding=encoding, newline="")
            lines = header_lines(wrapper if wrapper is not None else csv_file)
            records = csv.reader(lines, delimiter=delimiter, skipinitialspace=skip_initial_space, quotechar=quotechar, escapechar=escapechar, strict=True)
            headers = next(records, [])
            header_admitted = True
            if expected_columns is not None and headers != expected_columns:
                raise ValueError("CSV header does not match the expected ordered source columns.")
            if max_columns is not None and len(headers) > max_columns:
                raise ValueError("CSV input exceeds the configured column limit.")
            _admit_source_headers(headers)
            if allowed_columns is not None and not allowed_columns.issuperset(headers):
                raise ValueError("CSV header contains a column outside the allowed source columns.")
            if required_columns is not None and set(required_columns).difference(headers):
                raise ValueError("CSV header is missing required source columns.")
            _validate_record_width(lines, headers, max_rows, delimiter, skip_initial_space, quotechar=quotechar, max_record_chars=max_record_chars, max_field_chars=max_field_chars, escapechar=escapechar, max_records=max_records, require_record_terminator=require_record_terminator, expected_records=expected_records, reject_blank_records=reject_blank_records, single_line_records=single_line_records, reject_bare_quotes=reject_bare_quotes)
        except (gzip.BadGzipFile, EOFError, lzma.LZMAError, zlib.error, csv.Error) as exc:
            raise ValueError("CSV input is corrupt or incomplete, or its header exceeds parser limits.") from exc
        finally:
            try:
                if wrapper is not None:
                    wrapper.detach()
            finally:
                csv_file.seek(position)
    return headers


def _snapshot_csv_input(csv_file, max_bytes, encoding):
    """Snapshot bounded decompressed CSV bytes without consuming caller streams."""
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or not 1 <= max_bytes <= 64 * 1024 * 1024:
        raise ValueError("max_bytes must be an integer from 1 to 67108864.")
    def read_complete(source):
        buffer = io.BytesIO()
        units = 0
        kind = None
        encoder = None
        while units <= max_bytes:
            size = min(65536, max_bytes + 1 - units)
            chunk = source.read(size)
            if not isinstance(chunk, (str, bytes)):
                raise ValueError("CSV stream read must return bytes or text.")
            if len(chunk) > size:
                raise ValueError("CSV snapshot exceeded the requested block size.")
            if kind is not None and type(chunk) is not kind:
                raise ValueError("CSV stream read type must be consistent.")
            if kind is None:
                kind = type(chunk)
                if isinstance(chunk, str):
                    encoder = codecs.getincrementalencoder(encoding)()
            if not chunk:
                break
            encoded = encoder.encode(chunk, final=False) if encoder is not None else chunk
            # CP932 maps several distinct Unicode characters to the same bytes.
            if encoder is not None and encoding == "cp932" and encoded.decode(encoding) != chunk:
                raise ValueError("CSV text cannot round-trip through cp932. Use UTF-8 or original bytes.")
            units += len(encoded)
            if units > max_bytes:
                raise ValueError("CSV input exceeds the configured decompressed byte limit.")
            buffer.write(encoded)
        if encoder is not None:
            tail = encoder.encode("", final=True)
            units += len(tail)
            buffer.write(tail)
        if units > max_bytes:
            raise ValueError("CSV input exceeds the configured decompressed byte limit.")
        buffer.seek(0)
        return buffer
    if isinstance(csv_file, (str, os.PathLike)):
        path = Path(csv_file)
        if not path.is_file():
            raise ValueError("Bounded CSV input must be a local regular file or seekable stream.")
        opener = {".gz": gzip.open, ".bz2": bz2.open, ".xz": lzma.open}.get(path.suffix.lower(), open)
        try:
            with opener(path, "rb") as source:
                raw = read_complete(source)
        except (gzip.BadGzipFile, EOFError, lzma.LZMAError, zlib.error) as exc:
            raise ValueError("CSV input is corrupt or incomplete.") from exc
    else:
        if not all(hasattr(csv_file, name) for name in ("read", "seek", "tell")) or (hasattr(csv_file, "seekable") and not csv_file.seekable()):
            raise ValueError("Bounded CSV streams must be seekable.")
        position = csv_file.tell()
        try:
            raw = read_complete(csv_file)
        except (gzip.BadGzipFile, EOFError, lzma.LZMAError, zlib.error) as exc:
            raise ValueError("CSV input is corrupt or incomplete.") from exc
        finally:
            csv_file.seek(position)
    return raw


@contextmanager
def _local_csv_source(source, compression="infer", zip_member=None, member_limit=None):
    if compression not in ("infer", "none", "gzip", "bz2", "xz", "zip", "detect", None):
        raise ValueError("compression must be infer, none, gzip, bz2, xz, zip or detect.")
    if zip_member is not None:
        if not isinstance(zip_member, str) or not zip_member or "\x00" in zip_member:
            raise ValueError("zip_member must be a nonempty ZIP member name without NUL.")
        if not isinstance(source, (str, os.PathLike)) or (isinstance(source, str) and "://" in source):
            raise ValueError("zip_member requires a local ZIP path.")
    if compression is None:
        compression = "none"
    if not isinstance(source, (str, os.PathLike)) or (isinstance(source, str) and "://" in source):
        if compression != "infer" and (isinstance(source, str) or compression != "none"):
            raise ValueError("Explicit compression requires a local file path.")
        yield source
        return
    source = os.path.expanduser(os.fsdecode(source))
    descriptor = os.open(source, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    with ExitStack() as stack:
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise ValueError("CSV input must be a regular file.")
            raw = stack.enter_context(os.fdopen(descriptor, "rb"))
            descriptor = None
        finally:
            if descriptor is not None:
                os.close(descriptor)
        if compression == "detect":
            magic = raw.read(10)
            # BZh can also begin a column name. Check the level and
            # first block marker (or end marker for an empty stream).
            is_bzip2 = (
                magic.startswith(b"BZh") and b"1" <= magic[3:4] <= b"9"
                and magic[4:10] in (bytes.fromhex("314159265359"), bytes.fromhex("177245385090"))
            )
            raw.seek(0)
            suffix = (".gz" if magic.startswith(b"\x1f\x8b") else ".bz2" if is_bzip2 else ".xz" if magic.startswith(b"\xfd7zXZ\x00") else ".zip" if magic[:4] in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08") else "")
        else:
            suffix = Path(source).suffix.lower() if compression == "infer" else {"none": "", "gzip": ".gz", "bz2": ".bz2", "xz": ".xz", "zip": ".zip"}[compression]
        if zip_member is not None and suffix != ".zip":
            raise ValueError("zip_member requires ZIP compression.")
        if suffix == ".gz":
            raw = stack.enter_context(gzip.GzipFile(fileobj=raw))
        elif suffix == ".bz2":
            raw = stack.enter_context(bz2.BZ2File(raw))
        elif suffix == ".xz":
            raw = stack.enter_context(lzma.LZMAFile(raw))
        elif suffix == ".zip":
            try:
                archive = stack.enter_context(zipfile.ZipFile(raw))
                # Scan every original name, even after a match. ZipInfo
                # truncates at NUL and is_dir can fail on an empty name.
                selected = None
                matches = 0
                for candidate in archive.infolist():
                    if not candidate.orig_filename or "\x00" in candidate.orig_filename:
                        raise ValueError("ZIP member names must be nonempty and free of NUL.")
                    if candidate.is_dir():
                        continue
                    if zip_member is None or candidate.orig_filename == zip_member:
                        matches += 1
                        selected = candidate
                if matches != 1:
                    if zip_member is not None:
                        raise ValueError("zip_member must match exactly one non-directory entry.")
                    raise ValueError("ZIP CSV input must contain exactly one regular member.")
                member_type = stat.S_IFMT(selected.external_attr >> 16) if selected.create_system == 3 else 0
                # is_dir() only checks for a trailing slash. The DOS
                # directory and volume-label bits can also mark non-files.
                non_file = selected.external_attr & (0x10 | 0x08)
                if non_file or member_type not in (0, stat.S_IFREG):
                    raise ValueError("ZIP CSV input member must be a regular file, not a symlink or special file.")
                if selected.flag_bits & 1:
                    raise ValueError("Encrypted ZIP CSV input is not supported.")
                # A fast rejection only. The downstream snapshot still
                # enforces the limit on bytes actually read.
                if member_limit is not None and selected.file_size > member_limit:
                    raise ValueError("CSV input exceeds the configured decompressed byte limit.")
                raw = stack.enter_context(archive.open(selected))
            except (zipfile.BadZipFile, NotImplementedError) as exc:
                raise ValueError("ZIP CSV input is corrupt or uses unsupported compression.") from exc
        try:
            yield raw
        except OSError as exc:
            # BZ2Decompressor reports format errors without an errno.
            # Keep actual filesystem errors available to callers.
            if suffix != ".bz2" or exc.errno is not None or str(exc) != "Invalid data stream":
                raise
            raise ValueError("CSV input is corrupt or incomplete (bzip2).") from exc
        except zipfile.BadZipFile as exc:
            raise ValueError("ZIP CSV input is corrupt or incomplete.") from exc


def _validate_column_map(column_map):
    if column_map is None:
        return {}
    if not isinstance(column_map, dict) or any(not isinstance(k, str) or not k.strip() or not isinstance(v, str) or not v.strip() for k, v in column_map.items()):
        raise ValueError("column_map must map non-empty source names to non-empty destination names.")
    if any("\x00" in name for pair in column_map.items() for name in pair):
        raise ValueError("Column mapping names must not contain NUL characters.")
    if len(set(column_map.values())) != len(column_map):
        raise ValueError("Column mapping destinations must be unique.")
    return dict(column_map)


def _source_column(name, column_map):
    return next((source for source, target in column_map.items() if target == name), name)


def _rename_input_columns(frame, column_map):
    if not column_map:
        return frame
    if set(column_map).difference(frame.columns):
        raise ValueError("A mapped source column was not found.")
    frame = frame.rename(columns=column_map)
    if not frame.columns.is_unique:
        raise ValueError("Column mapping would create duplicate output columns.")
    return frame


def _validate_expected_columns(expected_columns):
    if expected_columns is None:
        return None
    if not isinstance(expected_columns, (list, tuple)) or not 1 <= len(expected_columns) <= 10000:
        raise ValueError("expected_columns must be an ordered list or tuple of 1..10000 column names.")
    if any(not isinstance(name, str) or not name.strip() or "\x00" in name for name in expected_columns):
        raise ValueError("expected_columns must contain non-empty names without NUL characters.")
    if len(set(expected_columns)) != len(expected_columns):
        raise ValueError("expected_columns must contain unique names.")
    return list(expected_columns)


def _detect_csv_encoding(source):
    """Inspect a bounded binary prefix and restore the caller position."""
    if not all(hasattr(source, name) for name in ("read", "seek", "tell")) or (hasattr(source, "seekable") and not source.seekable()):
        raise ValueError("Encoding detection requires a seekable binary input, not a URL or text stream.")
    position = source.tell()
    prefix = bytearray()
    try:
        while len(prefix) < 4:
            chunk = source.read(4 - len(prefix))
            if not isinstance(chunk, bytes):
                raise ValueError("Encoding detection requires a seekable binary input, not a URL or text stream.")
            if len(chunk) > 4 - len(prefix):
                raise ValueError("CSV stream read exceeded the requested prefix size.")
            if not chunk:
                break
            prefix.extend(chunk)
    except (gzip.BadGzipFile, EOFError, lzma.LZMAError, zlib.error) as exc:
        raise ValueError("CSV input is corrupt or incomplete during encoding detection.") from exc
    finally:
        try:
            source.seek(position)
        except (gzip.BadGzipFile, EOFError, lzma.LZMAError, zlib.error) as exc:
            raise ValueError("CSV input is corrupt or incomplete during encoding detection.") from exc
    prefix = bytes(prefix)
    if prefix.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        raise ValueError("UTF-32 CSV input is not supported; select a supported encoding explicitly.")
    if prefix.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    if prefix.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    return "utf-8"


def load_transactions(path, delimiter=",", max_rows=None, id_column=None, encoding="utf-8", max_bytes=None, expected_sha256=None, skip_initial_space=False, column_map=None, quotechar=chr(34), decimal=".", strip_headers=False, compression="infer", max_columns=None, expected_columns=None, max_header_chars=None, keep_na_text=False, normalize_headers=False, na_values=None, max_record_chars=None, casefold_headers=False, input_columns=None, thousands=None, max_field_chars=None, escapechar=None, max_records=None, require_record_terminator=False, max_decoded_chars=None, expected_records=None, zip_member=None, required_columns=None, reject_blank_records=False, single_line_records=False, reject_bare_quotes=False, allowed_columns=None, min_rows=None, unique_by=None, text_columns=None, sorted_by=None, nonblank_columns=None, single_line_header=False, reject_controls=False, round_trip_floats=False, finite_columns=None, grouped_by=None, iso_dates=None, within_group_order=None, offset_timestamps=None, max_group_rows=None):
    if max_group_rows is not None:
        if grouped_by is None:
            raise ValueError("max_group_rows requires grouped_by.")
        if isinstance(max_group_rows, bool) or not isinstance(max_group_rows, int) or max_group_rows < 1:
            raise ValueError("max_group_rows must be a positive integer.")
    if offset_timestamps is not None:
        offset_timestamps = _validate_expected_columns(offset_timestamps)
    if within_group_order is not None:
        within_group_order = _validate_expected_columns(within_group_order)
        if grouped_by is None:
            raise ValueError("within_group_order requires grouped_by.")
    if iso_dates is not None:
        iso_dates = _validate_expected_columns(iso_dates)
    if grouped_by is not None:
        grouped_by = _validate_expected_columns(grouped_by)
    if finite_columns is not None:
        finite_columns = _validate_expected_columns(finite_columns)
    if not isinstance(round_trip_floats, bool):
        raise ValueError("round_trip_floats must be a boolean.")
    if not isinstance(reject_controls, bool):
        raise ValueError("reject_controls must be a boolean.")
    if not isinstance(single_line_header, bool):
        raise ValueError("single_line_header must be a boolean.")
    if nonblank_columns is not None:
        nonblank_columns = _validate_expected_columns(nonblank_columns)
    if sorted_by is not None:
        sorted_by = _validate_expected_columns(sorted_by)
    if text_columns is not None:
        text_columns = _validate_expected_columns(text_columns)
    if unique_by is not None:
        try:
            unique_by = list(_validate_expected_columns(unique_by))
        except ValueError as exc:
            raise ValueError("unique_by requires distinct nonblank column names.") from exc
    if min_rows is not None:
        if type(min_rows) is not int or min_rows < 0:
            raise ValueError("min_rows must be a nonnegative integer.")
        if type(max_rows) is int and min_rows > max_rows:
            raise ValueError("min_rows cannot exceed max_rows.")
    if allowed_columns is not None:
        try:
            allowed_columns = frozenset(_validate_expected_columns(allowed_columns))
        except ValueError as exc:
            raise ValueError("allowed_columns requires 1..10000 distinct nonblank names without NUL.") from exc
    if not isinstance(reject_bare_quotes, bool):
        raise ValueError("reject_bare_quotes must be a boolean.")
    if not isinstance(single_line_records, bool):
        raise ValueError("single_line_records must be a boolean.")
    if not isinstance(reject_blank_records, bool):
        raise ValueError("reject_blank_records must be a boolean.")
    if required_columns is not None:
        try:
            required_columns = _validate_expected_columns(required_columns)
        except ValueError as exc:
            raise ValueError("required_columns must contain 1..10000 unique nonblank names without NUL.") from exc
    if expected_records is not None and (type(expected_records) is not int or expected_records < 0):
        raise ValueError("expected_records must be an integer of at least 0.")
    if max_decoded_chars is not None and (type(max_decoded_chars) is not int or max_decoded_chars < 1):
        raise ValueError("max_decoded_chars must be an integer of at least 1.")
    if not isinstance(require_record_terminator, bool):
        raise ValueError("require_record_terminator must be a boolean.")
    if max_records is not None and (isinstance(max_records, bool) or not isinstance(max_records, int) or not 1 <= max_records <= 10000000):
        raise ValueError("max_records must be an integer from 1 to 10000000.")
    if escapechar is not None and escapechar != chr(92):
        raise ValueError("escapechar must be a backslash or None.")
    if max_field_chars is not None and (isinstance(max_field_chars, bool) or not isinstance(max_field_chars, int) or not 1 <= max_field_chars <= 16777216):
        raise ValueError("max_field_chars must be an integer from 1 to 16777216.")
    if thousands is not None and (not isinstance(thousands, str) or thousands not in (",", ".", " ", "'")):
        raise ValueError("thousands must be a comma, dot, space or apostrophe.")
    if thousands is not None and thousands == decimal:
        raise ValueError("thousands and decimal separators must differ.")
    if input_columns is not None and (not isinstance(input_columns, (list, tuple)) or not 1 <= len(input_columns) <= 10000 or any(not isinstance(name, str) or not name.strip() or "\x00" in name for name in input_columns)):
        raise ValueError("input_columns must contain 1..10000 non-empty source column names without NUL.")
    if input_columns is not None and len(set(input_columns)) != len(input_columns):
        raise ValueError("input_columns must contain unique names.")
    input_columns = list(input_columns) if input_columns is not None else None
    if not isinstance(casefold_headers, bool):
        raise ValueError("casefold_headers must be a boolean.")
    if max_record_chars is not None and (isinstance(max_record_chars, bool) or not isinstance(max_record_chars, int) or not 1 <= max_record_chars <= 16777216):
        raise ValueError("max_record_chars must be an integer from 1 to 16777216.")
    if na_values is not None and (not isinstance(na_values, (list, tuple)) or not 1 <= len(na_values) <= 100 or any(not isinstance(value, str) or not 1 <= len(value) <= 256 or "\x00" in value for value in na_values)):
        raise ValueError("na_values must contain 1..100 non-empty text tokens of at most 256 characters without NUL.")
    na_values = list(na_values) if na_values is not None else None
    if not isinstance(normalize_headers, bool):
        raise ValueError("normalize_headers must be a boolean.")
    if not isinstance(keep_na_text, bool):
        raise ValueError("keep_na_text must be a boolean.")
    if max_header_chars is not None and (isinstance(max_header_chars, bool) or not isinstance(max_header_chars, int) or not 1 <= max_header_chars <= 16777216):
        raise ValueError("max_header_chars must be an integer from 1 to 16777216.")
    expected_columns = _validate_expected_columns(expected_columns)
    if max_columns is not None and (isinstance(max_columns, bool) or not isinstance(max_columns, int) or not 1 <= max_columns <= 10000):
        raise ValueError("max_columns must be an integer from 1 to 10000.")
    if compression not in ("infer", "none", "gzip", "bz2", "xz", "zip", "detect", None):
        raise ValueError("compression must be infer, none, gzip, bz2, xz, zip or detect.")
    if not isinstance(strip_headers, bool):
        raise ValueError("strip_headers must be a boolean.")
    if decimal not in (".", ","):
        raise ValueError("decimal must be a dot or comma.")
    if quotechar not in (chr(34), chr(39)):
        raise ValueError("quotechar must be a single or double quote.")
    column_map = _validate_column_map(column_map)
    if not isinstance(skip_initial_space, bool):
        raise ValueError("skip_initial_space must be a boolean.")
    if encoding not in ("utf-8", "utf-8-sig", "cp1252", "cp932", "gb18030", "latin-1", "utf-16", "utf-16-le", "utf-16-be", "detect"):
        raise ValueError("Unsupported input encoding.")
    if max_rows is not None and (isinstance(max_rows, bool) or not isinstance(max_rows, int) or not 1 <= max_rows <= 10_000_000):
        raise ValueError("max_rows must be an integer from 1 to 10000000.")
    if delimiter not in (",", ";", "\t", "|"):
        raise ValueError("Unsupported input delimiter.")
    if id_column is not None and (not isinstance(id_column, str) or not id_column.strip() or id_column in {"date", "type", "amount"}):
        raise ValueError("Ledger ID column must be a distinct source identifier.")
    if max_bytes is not None and (isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or not 1 <= max_bytes <= 64 * 1024 * 1024):
        raise ValueError("max_bytes must be an integer from 1 to 67108864.")
    if expected_sha256 is not None and (not isinstance(expected_sha256, str) or len(expected_sha256) != 64 or any(c not in "0123456789abcdefABCDEF" for c in expected_sha256)):
        raise ValueError("expected_sha256 must be a 64-character hexadecimal digest.")
    member_limit = max_bytes
    if member_limit is None and expected_sha256 is not None:
        member_limit = 64 * 1024 * 1024
    with _local_csv_source(path, **({"member_limit": member_limit} if member_limit is not None else {}), **({"zip_member": zip_member} if zip_member is not None else {}), **({"compression": compression} if compression != "infer" else {})) as path:
        if encoding == "detect":
            encoding = _detect_csv_encoding(path)
        if expected_sha256 is not None:
            if not isinstance(expected_sha256, str) or len(expected_sha256) != 64 or any(c not in "0123456789abcdefABCDEF" for c in expected_sha256):
                raise ValueError("expected_sha256 must be a 64-character hexadecimal digest.")
            path = _snapshot_csv_input(path, max_bytes if max_bytes is not None else 64 * 1024 * 1024, encoding)
            actual = hashlib.sha256(path.getbuffer()).hexdigest()
            if not hmac.compare_digest(actual, expected_sha256.lower()):
                raise ValueError("CSV input SHA-256 does not match the expected digest.")
        elif max_bytes is not None:
            path = _snapshot_csv_input(path, max_bytes, encoding)
        input_headers = _reject_duplicate_headers(path, delimiter, encoding=encoding, skip_initial_space=skip_initial_space, max_rows=max_rows, quotechar=quotechar, max_columns=max_columns, expected_columns=expected_columns, max_header_chars=max_header_chars, max_record_chars=max_record_chars, max_field_chars=max_field_chars, escapechar=escapechar, max_records=max_records, require_record_terminator=require_record_terminator, max_decoded_chars=max_decoded_chars, expected_records=expected_records, required_columns=required_columns, reject_blank_records=reject_blank_records, single_line_records=single_line_records, reject_bare_quotes=reject_bare_quotes, allowed_columns=allowed_columns, single_line_header=single_line_header, reject_controls=reject_controls)
        if max_records is not None and input_headers is None:
            raise ValueError("Source record admission requires a local path or seekable stream, not a URL.")
        if max_decoded_chars is not None and input_headers is None:
            raise ValueError("max_decoded_chars requires a local file or seekable stream.")
        if expected_records is not None and input_headers is None:
            raise ValueError("expected_records requires a local file or seekable stream.")
        if require_record_terminator and input_headers is None:
            raise ValueError("Source record admission requires a local path or seekable stream, not a URL.")
        if max_field_chars is not None and input_headers is None:
            raise ValueError("Field character admission requires a local path or seekable stream, not a URL.")
        if max_record_chars is not None and input_headers is None:
            raise ValueError("Record character admission requires a local path or seekable stream, not a URL.")
        if max_header_chars is not None and input_headers is None:
            raise ValueError("Header character admission requires a local path or seekable stream, not a URL.")
        if reject_bare_quotes and input_headers is None:
            raise ValueError("Bare quote checks require a local path or seekable stream.")
        if reject_controls and input_headers is None:
            raise ValueError("Control checks require a local path or seekable stream.")
        if single_line_header and input_headers is None:
            raise ValueError("Single-line headers require a local path or seekable stream.")
        if single_line_records and input_headers is None:
            raise ValueError("Single-line record checks require a local path or seekable stream.")
        if reject_blank_records and input_headers is None:
            raise ValueError("Blank record checks require a local path or seekable stream.")
        if allowed_columns is not None and input_headers is None:
            raise ValueError("Allowed columns require a local path or seekable stream.")
        if required_columns is not None and input_headers is None:
            raise ValueError("Required columns need a local path or seekable stream.")
        if expected_columns is not None and input_headers is None:
            raise ValueError("Expected schema admission requires a local path or seekable stream, not a URL.")
        if max_columns is not None and input_headers is None:
            raise ValueError("Column admission requires a local path or seekable stream, not a URL.")
        if strip_headers:
            if input_headers is None:
                raise ValueError("Header stripping requires a local path or seekable input stream, not a URL.")
            input_headers = [name.strip() for name in input_headers]
            if len(set(input_headers)) != len(input_headers):
                raise ValueError("Stripping input headers would create duplicate column names.")
        if casefold_headers:
            if input_headers is None:
                raise ValueError("Header case folding requires a local path or seekable stream, not a URL.")
            input_headers = [name.casefold() for name in input_headers]
            if len(set(input_headers)) != len(input_headers):
                raise ValueError("Case folding input headers would create duplicate column names.")
        if normalize_headers:
            if input_headers is None:
                raise ValueError("Header normalization requires a local path or seekable stream, not a URL.")
            input_headers = [unicodedata.normalize("NFC", name) for name in input_headers]
            if len(set(input_headers)) != len(input_headers):
                raise ValueError("Normalizing input headers would create duplicate column names.")
        if input_columns is not None:
            if input_headers is None:
                raise ValueError("Column projection requires a local path or seekable stream, not a URL.")
            if set(input_columns).difference(input_headers):
                raise ValueError("A selected input column was not found after header transforms.")
        if (offset_timestamps or finite_columns or grouped_by or within_group_order or iso_dates or column_map or nonblank_columns or sorted_by or text_columns or unique_by or id_column is not None) and input_headers is not None:
            # Keep source order while avoiding a scan of the entire
            # projection for each input header.
            selected = set(input_columns) if input_columns is not None else None
            materialized_headers = [name for name in input_headers if selected is None or name in selected]
            if set(column_map).difference(materialized_headers):
                raise ValueError("A mapped source column was not found.")
            mapped_headers = [column_map.get(name, name) for name in materialized_headers]
            if len(set(mapped_headers)) != len(mapped_headers):
                raise ValueError("Column mapping would create duplicate output columns.")
            if id_column is not None and id_column not in mapped_headers:
                raise ValueError("Ledger ID column was not found.")
            if offset_timestamps and set(offset_timestamps).difference(mapped_headers):
                raise ValueError("Timestamp columns must be present after mapping.")
            if iso_dates and set(iso_dates).difference(mapped_headers):
                raise ValueError("iso_dates columns must be present after mapping.")
            if within_group_order and set(within_group_order).difference(mapped_headers):
                raise ValueError("within_group_order columns must be present after mapping.")
            if finite_columns and set(finite_columns).difference(mapped_headers):
                raise ValueError("Numeric columns must be present after mapping.")
            if grouped_by and set(grouped_by).difference(mapped_headers):
                raise ValueError("Grouping columns must be present after mapping.")
            if nonblank_columns and set(nonblank_columns).difference(mapped_headers):
                raise ValueError("Nonblank columns must be present after mapping.")
            if sorted_by and set(sorted_by).difference(mapped_headers):
                raise ValueError("Sort columns must be present after mapping.")
            if unique_by and set(unique_by).difference(mapped_headers):
                raise ValueError("CSV key columns must be present after mapping.")
        text_options = {}
        if text_columns:
            if input_headers is None or set(text_columns).difference(mapped_headers):
                raise ValueError("Text columns must be present after mapping.")
            targets = set(text_columns)
            sources = [name for name in materialized_headers if column_map.get(name, name) in targets]
            if id_column in targets:
                raise ValueError("Text columns conflict with the ledger ID converter.")
            text_options["dtype"] = dict.fromkeys(sources, str)
        try:
            frame = pd.read_csv(path, **({"float_precision": "round_trip"} if round_trip_floats else {}), **text_options, **({"escapechar": escapechar} if escapechar is not None else {}), **({"thousands": thousands} if thousands is not None else {}), **({"usecols": input_columns} if input_columns is not None else {}), **({"na_values": na_values} if na_values is not None else {}), **({"keep_default_na": False} if keep_na_text else {}), **({"header": 0, "names": input_headers} if strip_headers or normalize_headers or casefold_headers else {}), **({"decimal": decimal} if decimal != "." else {}), **({"quotechar": quotechar} if quotechar != chr(34) else {}), **({"skipinitialspace": True} if skip_initial_space else {}), **({"encoding": encoding} if encoding != "utf-8" else {}), **({"converters": {_source_column(id_column, column_map): lambda value: "__id__" + value}} if id_column is not None else {}), **({"nrows": max_rows + 1} if max_rows is not None else {}), **({"sep": delimiter} if delimiter != "," else {}))
        except (gzip.BadGzipFile, EOFError, lzma.LZMAError, zlib.error) as exc:
            raise ValueError("CSV input is corrupt or incomplete.") from exc
        frame = _rename_input_columns(frame, column_map)
        if id_column is not None:
            if id_column not in frame.columns:
                raise ValueError("Ledger ID column was not found.")
            frame[id_column] = frame[id_column].astype("string").str.slice(6)
        if nonblank_columns or unique_by or sorted_by or finite_columns or grouped_by or iso_dates or offset_timestamps:
            checked = set()

            def require_values(names, absent, blank):
                if set(names).difference(frame.columns):
                    raise ValueError(absent)
                for name in names:
                    if name in checked:
                        continue
                    column = frame[name]
                    if column.isna().any():
                        raise ValueError(blank)
                    # Numeric columns cannot contain whitespace-only strings.
                    if not pd.api.types.is_numeric_dtype(column.dtype):
                        if any(isinstance(v, str) and not v.strip() for v in column):
                            raise ValueError(blank)
                    checked.add(name)

            if offset_timestamps:
                from datetime import datetime as event_time
                from re import compile as compile_pattern
                require_values(offset_timestamps, "Timestamp columns must be present after mapping.",
                               "A required timestamp is blank.")
                pattern = compile_pattern(
                    r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})"
                    r"(?:\.([0-9]{1,6}))?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
                )
                for name in offset_timestamps:
                    for row, value in enumerate(frame[name], 1):
                        match = pattern.fullmatch(value) if isinstance(value, str) else None
                        try:
                            if not match:
                                raise ValueError
                            event_time.fromisoformat(match[1])
                        except ValueError as exc:
                            raise ValueError(f"Invalid offset timestamp in {name!r} at data row {row}.") from exc
            if iso_dates:
                from datetime import date as calendar_date
                require_values(iso_dates, "iso_dates columns must be present after mapping.",
                               "A required ISO date is blank.")
                for name in iso_dates:
                    for row, value in enumerate(frame[name], 1):
                        try:
                            if not isinstance(value, str) or calendar_date.fromisoformat(value).isoformat() != value:
                                raise ValueError
                        except ValueError as exc:
                            raise ValueError(f"Expected YYYY-MM-DD in {name!r} at data row {row}.") from exc
            if finite_columns:
                import math
                require_values(finite_columns, "Numeric columns must be present after mapping.",
                               "Expected finite numbers, found missing or blank values.")
                for name in finite_columns:
                    for row, value in enumerate(frame[name], 1):
                        try:
                            valid = not isinstance(value, (bool, complex)) and math.isfinite(float(value))
                        except (TypeError, ValueError, OverflowError):
                            valid = False
                        if not valid:
                            raise ValueError(f"Expected a finite number in {name!r} at data row {row}.")
            if grouped_by:
                require_values(grouped_by, "Grouping columns must be present after mapping.",
                               "Grouping columns must contain nonblank values.")
                if within_group_order:
                    require_values(within_group_order, "within_group_order columns must be present after mapping.",
                                   "Within-group sort fields cannot be blank.")
                    order_keys = zip(*(frame[name].array for name in within_group_order))
                seen = set()
                last = None
                group_size = 0
                for row, group in enumerate(zip(*(frame[name].array for name in grouped_by)), 1):
                    if within_group_order:
                        current = next(order_keys)
                        try:
                            if group == last and current < last_order:
                                raise ValueError(f"Group out of order at data row {row}.")
                        except TypeError as exc:
                            raise ValueError(f"Incomparable group keys at data row {row}.") from exc
                        last_order = current
                    if group == last:
                        group_size += 1
                        if max_group_rows is not None and group_size > max_group_rows:
                            raise ValueError(f"CSV group exceeds its row limit at data row {row}.")
                        continue
                    group_size = 1
                    try:
                        if group in seen:
                            raise ValueError(f"Noncontiguous CSV group at data row {row}.")
                        seen.add(group)
                    except TypeError as exc:
                        raise ValueError("Grouping columns require hashable values.") from exc
                    last = group
            if nonblank_columns:
                require_values(nonblank_columns, "Nonblank columns must be present after mapping.",
                               "A required CSV field contains a missing or blank value.")
            if unique_by:
                require_values(unique_by, "CSV key columns must be present after mapping.",
                               "CSV key columns must contain nonblank values.")
                if frame.duplicated(subset=unique_by).any():
                    raise ValueError("CSV contains duplicate key combinations.")
            if sorted_by:
                require_values(sorted_by, "Sort columns must be present after mapping.",
                               "Sort columns must contain nonblank values.")
        if sorted_by:
            # Reuse the underlying arrays and retain only two key tuples.
            keys = zip(*(frame[name].array for name in sorted_by))
            previous = next(keys, None)
            for position, key in enumerate(keys, start=2):
                try:
                    reversed_pair = key < previous
                except TypeError as exc:
                    raise ValueError(f"Incomparable CSV sort values at data row {position}.") from exc
                if reversed_pair:
                    raise ValueError(f"CSV rows are out of order at data row {position}.")
                previous = key
        if min_rows is not None and len(frame) < min_rows:
            raise ValueError("CSV input falls short of the minimum row count.")
        if max_rows is not None and len(frame) > max_rows:
            raise ValueError("CSV input exceeds the configured row limit.")
        if id_column is not None:
            identifiers = frame[id_column].str.strip()
            if identifiers.isna().any() or identifiers.eq("").any() or identifiers.duplicated().any():
                raise ValueError("Ledger IDs must be non-empty and unique within each input file.")
        return frame


def main(argv=None):
    parser = argparse.ArgumentParser(description="Calculate KPIs from transaction CSV data.")
    parser.add_argument("csv_file", help="CSV containing date, amount, and type columns")
    parser.add_argument("--start-date", help="Inclusive reporting start date (YYYY-MM-DD)")
    parser.add_argument("--end-date", help="Inclusive reporting end date (YYYY-MM-DD)")
    parser.add_argument("--json-output", help="Atomically save KPI metrics as JSON")
    parser.add_argument("--compare-csv", help="Previous-period CSV for revenue, expense and profit changes")
    parser.add_argument("--json", action="store_true", help="Print only a machine-readable KPI report on success")
    parser.add_argument("--monthly", action="store_true", help="Include calendar-month KPI breakdowns within the selected reporting range")
    parser.add_argument("--delimiter", choices=(",", ";", "tab", "|"), default=",", help="Input CSV delimiter; exports remain comma-separated")
    parser.add_argument("--compare-start-date", help="Inclusive start date within the comparison CSV")
    parser.add_argument("--compare-end-date", help="Inclusive end date within the comparison CSV")
    parser.add_argument("--group-by", choices=("month", "quarter", "year"), help="Include KPI breakdowns by calendar reporting period")
    parser.add_argument("--max-input-rows", type=int, help="Reject CSV files exceeding this raw row budget (1..10000000)")
    parser.add_argument("--id-column", help="Validate unique ledger IDs before period filtering")
    parser.add_argument("--encoding", choices=("utf-8", "utf-8-sig", "cp1252", "cp932", "gb18030", "latin-1", "utf-16", "utf-16-le", "utf-16-be", "detect"), default="utf-8", help="Input CSV text encoding; output encoding remains UTF-8")
    parser.add_argument("--max-input-bytes", type=int, help="Snapshot and bound each decompressed CSV input (1..67108864 bytes)")
    parser.add_argument("--expect-input-sha256", help="Require the main CSV input to match this SHA-256 of decompressed bytes")
    parser.add_argument("--skip-initial-space", action="store_true", help="Ignore spaces after delimiters consistently in headers and data")
    parser.add_argument("--rename-column", action="append", default=[], metavar="SOURCE=TARGET", help="Map supplier column names to canonical names; repeatable")
    parser.add_argument("--quotechar", choices=(chr(34),chr(39)), default=chr(34), help="Input CSV quoting character; output dialect is unchanged")
    parser.add_argument("--decimal", choices=(".",","), default=".", help="Numeric decimal mark used by the input CSV")
    parser.add_argument("--strip-headers", action="store_true", help="Trim supplier column names before mapping and parsing; reject resulting collisions")
    parser.add_argument("--input-compression", choices=("infer","none","gzip","bz2","xz","zip","detect"), default="infer", help="Override local CSV compression when filenames lack or misstate their suffix")
    parser.add_argument("--max-input-columns", type=int, help="Reject raw source headers exceeding this column count (1..10000)")
    parser.add_argument("--expect-column", action="append", help="Require exact raw source headers in this order; repeat for each column")
    parser.add_argument("--max-header-chars", type=int, help="Bound decoded raw header plus leading blank prefix characters (1..16777216)")
    parser.add_argument("--keep-na-text", action="store_true", help="Preserve literal NA/N/A/NULL supplier text instead of pandas default missing-token conversion")
    parser.add_argument("--normalize-headers", action="store_true", help="Normalize decoded input column names to Unicode NFC before aliases; reject collisions")
    parser.add_argument("--na-value", action="append", help="Treat a supplier token as missing using pandas NA matching; repeat up to 100 times, 1..256 characters each")
    parser.add_argument("--max-record-chars", type=int, help="Bound each decoded raw data record, excluding record terminators (1..16777216)")
    parser.add_argument("--casefold-headers", action="store_true", help="Apply Unicode case folding to supplier column names before NFC/aliases; reject collisions")
    parser.add_argument("--input-column", action="append", help="Parse only selected source columns after header transforms and before aliases; repeatable")
    parser.add_argument("--thousands", choices=[",", ".", " ", "\'"], help="Grouping separator for numeric source fields; must differ from --decimal")
    parser.add_argument("--max-field-chars", type=int, help="Bound raw decoded data-field characters, including quote syntax (1..16777216)")
    parser.add_argument("--escapechar", choices=[chr(92)], help="Interpret backslash escapes consistently in source headers and data")
    parser.add_argument("--max-source-records", type=int, help="Bound all logical body records including blank records (1..10000000)")
    parser.add_argument("--require-record-terminator", action="store_true", help="Require each nonempty raw data record to end with CR/LF/CRLF")
    parser.add_argument("--max-decoded-chars", type=int, help="Limit decoded characters including the header, leading whitespace and line endings")
    parser.add_argument("--expected-records", type=int, help="Require exactly this many source body records including blanks")
    parser.add_argument("--zip-member", help="Exact member name within a local ZIP archive")
    parser.add_argument("--require-column", dest="required_columns", action="append", help="Require a raw source header (repeatable, any order)")
    parser.add_argument("--reject-blank-records", action="store_true", help="Reject blank data records before parsing")
    parser.add_argument("--single-line-records", action="store_true", help="Reject line breaks within CSV body records")
    parser.add_argument("--reject-bare-quotes", action="store_true", help="Reject unescaped quotes within unquoted data fields")
    parser.add_argument("--allow-column", dest="allowed_columns", action="append", help="Permit a raw source column (repeatable, any subset)")
    parser.add_argument("--min-rows", type=int, help="Require this many loaded data rows before filtering")
    parser.add_argument("--unique-by", action="append", help="Require a unique key after mapping (repeat for composite keys)")
    parser.add_argument("--text-column", dest="text_columns", action="append", help="Read a mapped column as text (repeatable)")
    parser.add_argument("--sorted-by", dest="sorted_by", action="append", help="Require ascending order by mapped columns (repeat in priority order)")
    parser.add_argument("--nonblank-column", dest="nonblank_columns", action="append", help="Require values in a mapped column (repeatable)")
    parser.add_argument("--single-line-header", action="store_true", help="Reject quoted or escaped newlines in CSV headers")
    parser.add_argument("--reject-controls", action="store_true", help="Reject control characters except tab and line endings")
    parser.add_argument("--round-trip-floats", dest="round_trip_floats", action="store_true", help="preserve binary64 round trips on high-precision CSV input")
    parser.add_argument("--finite-column", dest="finite_columns", action="append", help="validate mapped CSV measurements for finite numeric values")
    parser.add_argument("--grouped-by", dest="grouped_by", action="append", help="detect fragmented batches with composite CSV grouping keys")
    parser.add_argument("--iso-date", dest="iso_dates", action="append", help="validate mapped calendar dates without coercing source fields")
    parser.add_argument("--within-group-order", dest="within_group_order", action="append", help="check ordering independently inside each contiguous batch")
    parser.add_argument("--offset-timestamp", dest="offset_timestamps", action="append", help="validate offset-aware timestamps in mapped event columns")
    parser.add_argument("--max-group-rows", dest="max_group_rows", type=int, help="bound the size of individual contiguous CSV batches")
    args = parser.parse_args(argv)
    if args.max_field_chars is not None and not 1 <= args.max_field_chars <= 16777216:
        parser.error("--max-field-chars must be from 1 to 16777216")
    if args.max_record_chars is not None and not 1 <= args.max_record_chars <= 16777216:
        parser.error("--max-record-chars must be from 1 to 16777216")
    if args.max_header_chars is not None and not 1 <= args.max_header_chars <= 16777216:
        parser.error("--max-header-chars must be from 1 to 16777216")
    if args.max_input_columns is not None and not 1 <= args.max_input_columns <= 10000:
        parser.error("--max-input-columns must be from 1 to 10000")
    args.column_map = {}
    for specification in args.rename_column:
        source, separator, target = specification.partition("=")
        if not separator or not source.strip() or not target.strip() or source in args.column_map:
            parser.error("--rename-column requires unique SOURCE=TARGET mappings")
        args.column_map[source] = target
    if args.max_input_bytes is not None and not 1 <= args.max_input_bytes <= 64 * 1024 * 1024:
        parser.error("--max-input-bytes must be from 1 to 67108864")
    if args.max_input_rows is not None and not 1 <= args.max_input_rows <= 10_000_000:
        parser.error("--max-input-rows must be from 1 to 10000000")
    if args.monthly and args.group_by:
        parser.error("Use --monthly or --group-by, not both")
    if (args.compare_start_date is not None or args.compare_end_date is not None) and not args.compare_csv:
        parser.error("Comparison date filters require --compare-csv")
    delimiter = "\t" if args.delimiter == "tab" else args.delimiter

    try:
        df = load_transactions(args.csv_file, **({"max_group_rows": args.max_group_rows} if args.max_group_rows is not None else {}),  **({"offset_timestamps": args.offset_timestamps} if args.offset_timestamps is not None else {}),  **({"within_group_order": args.within_group_order} if args.within_group_order is not None else {}),  **({"iso_dates": args.iso_dates} if args.iso_dates is not None else {}),  **({"grouped_by": args.grouped_by} if args.grouped_by is not None else {}),  **({"finite_columns": args.finite_columns} if args.finite_columns is not None else {}),  **({"round_trip_floats": args.round_trip_floats} if args.round_trip_floats is not False else {}),  **({"reject_controls": args.reject_controls} if args.reject_controls else {}),  **({"single_line_header": args.single_line_header} if args.single_line_header else {}),  **({"nonblank_columns": args.nonblank_columns} if args.nonblank_columns is not None else {}),  **({"sorted_by": args.sorted_by} if args.sorted_by is not None else {}),  **({"text_columns": args.text_columns} if args.text_columns is not None else {}),  **({"unique_by": args.unique_by} if args.unique_by is not None else {}),  **({"min_rows": args.min_rows} if args.min_rows is not None else {}),  **({"allowed_columns": args.allowed_columns} if args.allowed_columns is not None else {}),  **({"reject_bare_quotes": args.reject_bare_quotes} if args.reject_bare_quotes else {}),  **({"single_line_records": args.single_line_records} if args.single_line_records else {}),  **({"reject_blank_records": args.reject_blank_records} if args.reject_blank_records else {}),  **({"required_columns": args.required_columns} if args.required_columns is not None else {}),  **({"zip_member": args.zip_member} if args.zip_member is not None else {}),  **({"expected_records": args.expected_records} if args.expected_records is not None else {}),  **({"max_decoded_chars": args.max_decoded_chars} if args.max_decoded_chars is not None else {}),  **({"require_record_terminator": args.require_record_terminator} if args.require_record_terminator else {}),  **({"max_records": args.max_source_records} if args.max_source_records is not None else {}),  **({"escapechar": args.escapechar} if args.escapechar is not None else {}),  **({"max_field_chars": args.max_field_chars} if args.max_field_chars is not None else {}),  **({"thousands": args.thousands} if args.thousands is not None else {}),  **({"input_columns": args.input_column} if args.input_column is not None else {}),  **({"casefold_headers": args.casefold_headers} if args.casefold_headers else {}),  **({"max_record_chars": args.max_record_chars} if args.max_record_chars is not None else {}),  **({"na_values": args.na_value} if args.na_value is not None else {}),  **({"normalize_headers": args.normalize_headers} if args.normalize_headers else {}),  **({"keep_na_text": args.keep_na_text} if args.keep_na_text else {}),  **({"max_header_chars": args.max_header_chars} if args.max_header_chars is not None else {}),  **({"expected_columns": args.expect_column} if args.expect_column is not None else {}),  **({"max_columns": args.max_input_columns} if args.max_input_columns is not None else {}),  **({"compression": args.input_compression} if args.input_compression != "infer" else {}),  **({"strip_headers": True} if args.strip_headers else {}), **({"decimal": args.decimal} if args.decimal != "." else {}), **({"quotechar": args.quotechar} if args.quotechar != chr(34) else {}), **({"column_map": args.column_map} if args.column_map else {}), **({"skip_initial_space": True} if args.skip_initial_space else {}), **({"expected_sha256": args.expect_input_sha256} if args.expect_input_sha256 is not None else {}), **({"max_bytes": args.max_input_bytes} if args.max_input_bytes is not None else {}), **({"encoding": args.encoding} if args.encoding != "utf-8" else {}), **({"id_column": args.id_column} if args.id_column is not None else {}), **({"max_rows": args.max_input_rows} if args.max_input_rows is not None else {}), **({"delimiter": delimiter} if delimiter != "," else {}))
        if args.start_date is not None or args.end_date is not None:
            df = filter_transactions_by_period(
                df, start_date=args.start_date, end_date=args.end_date
            )
        summary = calculate_kpis(df, print_report=not args.json)
        if args.monthly:
            summary["monthly"] = monthly_kpis(df)
            if not args.json:
                print("Monthly KPIs:", json.dumps(summary["monthly"], allow_nan=False))
        if args.group_by:
            summary["period_breakdown"] = {"frequency": args.group_by, "periods": period_kpis(df, args.group_by)}
            if not args.json:
                print("Period KPIs:", json.dumps(summary["period_breakdown"], allow_nan=False))
        if args.compare_csv:
            previous_frame = load_transactions(args.compare_csv, **({"max_group_rows": args.max_group_rows} if args.max_group_rows is not None else {}),  **({"offset_timestamps": args.offset_timestamps} if args.offset_timestamps is not None else {}),  **({"within_group_order": args.within_group_order} if args.within_group_order is not None else {}),  **({"iso_dates": args.iso_dates} if args.iso_dates is not None else {}),  **({"grouped_by": args.grouped_by} if args.grouped_by is not None else {}),  **({"finite_columns": args.finite_columns} if args.finite_columns is not None else {}),  **({"round_trip_floats": args.round_trip_floats} if args.round_trip_floats is not False else {}),  **({"reject_controls": args.reject_controls} if args.reject_controls else {}),  **({"single_line_header": args.single_line_header} if args.single_line_header else {}),  **({"nonblank_columns": args.nonblank_columns} if args.nonblank_columns is not None else {}),  **({"sorted_by": args.sorted_by} if args.sorted_by is not None else {}),  **({"text_columns": args.text_columns} if args.text_columns is not None else {}),  **({"unique_by": args.unique_by} if args.unique_by is not None else {}),  **({"min_rows": args.min_rows} if args.min_rows is not None else {}),  **({"allowed_columns": args.allowed_columns} if args.allowed_columns is not None else {}),  **({"reject_bare_quotes": args.reject_bare_quotes} if args.reject_bare_quotes else {}),  **({"single_line_records": args.single_line_records} if args.single_line_records else {}),  **({"reject_blank_records": args.reject_blank_records} if args.reject_blank_records else {}),  **({"required_columns": args.required_columns} if args.required_columns is not None else {}),  **({"zip_member": args.zip_member} if args.zip_member is not None else {}),  **({"expected_records": args.expected_records} if args.expected_records is not None else {}),  **({"max_decoded_chars": args.max_decoded_chars} if args.max_decoded_chars is not None else {}),  **({"require_record_terminator": args.require_record_terminator} if args.require_record_terminator else {}),  **({"max_records": args.max_source_records} if args.max_source_records is not None else {}),  **({"escapechar": args.escapechar} if args.escapechar is not None else {}),  **({"max_field_chars": args.max_field_chars} if args.max_field_chars is not None else {}),  **({"thousands": args.thousands} if args.thousands is not None else {}),  **({"input_columns": args.input_column} if args.input_column is not None else {}),  **({"casefold_headers": args.casefold_headers} if args.casefold_headers else {}),  **({"max_record_chars": args.max_record_chars} if args.max_record_chars is not None else {}),  **({"na_values": args.na_value} if args.na_value is not None else {}),  **({"normalize_headers": args.normalize_headers} if args.normalize_headers else {}),  **({"keep_na_text": args.keep_na_text} if args.keep_na_text else {}),  **({"max_header_chars": args.max_header_chars} if args.max_header_chars is not None else {}),  **({"expected_columns": args.expect_column} if args.expect_column is not None else {}),  **({"max_columns": args.max_input_columns} if args.max_input_columns is not None else {}),  **({"compression": args.input_compression} if args.input_compression != "infer" else {}),  **({"strip_headers": True} if args.strip_headers else {}), **({"decimal": args.decimal} if args.decimal != "." else {}), **({"quotechar": args.quotechar} if args.quotechar != chr(34) else {}), **({"column_map": args.column_map} if args.column_map else {}), **({"skip_initial_space": True} if args.skip_initial_space else {}), **({"max_bytes": args.max_input_bytes} if args.max_input_bytes is not None else {}), **({"encoding": args.encoding} if args.encoding != "utf-8" else {}), **({"id_column": args.id_column} if args.id_column is not None else {}), **({"max_rows": args.max_input_rows} if args.max_input_rows is not None else {}), **({"delimiter": delimiter} if delimiter != "," else {}))
            if args.compare_start_date is not None or args.compare_end_date is not None:
                previous_frame = filter_transactions_by_period(previous_frame, args.compare_start_date, args.compare_end_date)
            previous = calculate_kpis(previous_frame, print_report=not args.json)
            summary["comparison"] = compare_periods(summary, previous)
            summary["comparison_period"] = {"period_start": previous["period_start"], "period_end": previous["period_end"], "overlaps_current": summary["period_start"] <= previous["period_end"] and previous["period_start"] <= summary["period_end"]}
            if not args.json:
                print("Period comparison:", json.dumps(summary["comparison"], allow_nan=False))
                if summary["comparison_period"]["overlaps_current"]:
                    print("Comparison period overlaps the current reporting period.")
        if args.json_output:
            source = Path(args.csv_file).resolve()
            output = Path(args.json_output).expanduser().resolve()
            protected = [source]
            if args.compare_csv:
                protected.append(Path(args.compare_csv).resolve())
            if any(output == path or (output.exists() and output.samefile(path)) for path in protected):
                raise ValueError("JSON output must differ from the input CSV.")
            export_json(summary, output)
        if args.json:
            print(json.dumps(summary, allow_nan=False))
        return 0
    except (OSError, pd.errors.ParserError, ValueError) as exc:
        print(f"❌ Error: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

