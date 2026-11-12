"""Tiny Excel/CSV reading helpers built on openpyxl only.

The app deliberately does not use pandas/numpy: those ship compiled DLLs that some Windows security policies
(Application Control / Smart App Control) refuse to load. openpyxl is pure Python.
"""
import datetime
import math

from openpyxl import load_workbook

DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%d-%b-%Y", "%d %b %Y", "%b %d, %Y", "%Y-%m-%d %H:%M:%S", "%m/%d/%y")


def isna(v):
    return v is None or (isinstance(v, float) and math.isnan(v)) or (isinstance(v, str) and v.strip() == "")


def to_dt(v):
    """A datetime for date cells / date-looking text, otherwise None."""
    if isinstance(v, datetime.datetime):
        return v
    if isinstance(v, datetime.date):
        return datetime.datetime(v.year, v.month, v.day)
    if isinstance(v, str):
        s = v.strip()
        for f in DATE_FORMATS:
            try:
                return datetime.datetime.strptime(s, f)
            except ValueError:
                pass
    return None


class Table:
    """rows: list of (position, {column: value}); position is the 0-based data-row index after the header."""

    def __init__(self, columns, rows):
        self.columns, self.rows = columns, rows

    def where(self, fn):
        return Table(self.columns, [(i, r) for i, r in self.rows if fn(r)])

    def iterrows(self):
        return iter(self.rows)

    def __len__(self):
        return len(self.rows)


class Workbook:
    def __init__(self, path):
        self.wb = load_workbook(path, data_only=True, read_only=True)  # data_only: use the values Excel last calculated
        self.sheet_names = list(self.wb.sheetnames)

    def table(self, sheet, header=0):
        ws = self.wb[sheet]
        grid = list(ws.iter_rows(values_only=True))
        if header >= len(grid):
            return Table([], [])
        head = [(str(c).strip() if c is not None else "") for c in grid[header]]
        keep = [(j, h) for j, h in enumerate(head) if h and not h.startswith("Unnamed")]
        rows = []
        for i, row in enumerate(grid[header + 1:]):
            rec = {h: (row[j] if j < len(row) else None) for j, h in keep}
            rows.append((i, rec))
        # like a spreadsheet user would expect: drop the empty rows at the very end
        while rows and all(isna(v) for v in rows[-1][1].values()):
            rows.pop()
        return Table([h for _, h in keep], rows)

    def close(self):
        self.wb.close()
