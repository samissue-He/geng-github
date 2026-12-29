"""Pure text formatter fixture with no network calls or secret access."""


def align_table_cells(rows: list[list[str]]) -> list[str]:
    if not rows:
        return []
    widths = [max(len(row[idx]) for row in rows) for idx in range(len(rows[0]))]
    return [" | ".join(cell.ljust(widths[idx]) for idx, cell in enumerate(row)) for row in rows]
