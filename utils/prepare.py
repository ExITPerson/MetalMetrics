from datetime import datetime, date


def _to_date(value) -> date | None:
    if not value:
        return None
    if isinstance(value, date):
        return value
    try:
        return datetime.strptime(value, '%Y-%m-%d').date()
    except (ValueError, TypeError):
        try:
            return datetime.strptime(value, '%d.%m.%Y').date()
        except (ValueError, TypeError):
            return None


def _to_int(value) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (ValueError, TypeError):
        return None


def prepare_company_row(data: list[dict]) -> list[tuple]:
    return [
        (
            str(item.get('inn') or ''),
            str(item.get('name') or ''),
            str(item.get('status') or ''),
            _to_int(item.get('priority')),
            _to_date(item.get('date_registration')),
            _to_date(item.get('date_liquidation')),
            str(item.get('okved_id') or ''),
            str(item.get('okved_name') or ''),
            str(item.get('region_id') or ''),
            str(item.get('region_name') or ''),
        )
        for item in data
    ]

def prepare_link_row(data: dict) -> list[tuple]:
    return [
        (
            str(data.get('inn') or ''),
            str(data.get('link') or ''),
        )
    ]

def _to_float(value) -> float:
    if value is None:
        return 0.0
    try:
        return float(value)
    except (ValueError, TypeError):
        return 0.0


def prepare_financials_rows(data: dict) -> list[tuple]:
    inn = str(data.get('inn') or '')
    financials = data.get('financials') or []

    rows = []
    for item in financials:
        year = item.get('year')
        if not year:
            continue
        try:
            year_int = int(year)
        except (ValueError, TypeError):
            continue

        rows.append((
            inn,
            year_int,
            _to_float(item.get('revenue_value')),
            str(item.get('revenue_text') or ''),
            _to_float(item.get('profit_value')),
            str(item.get('profit_text') or ''),
        ))
    return rows

def prepare_net_debt_rows(data: dict) -> list[tuple]:
    inn = str(data.get('inn') or '')
    net_debt = data.get('net_debt') or []

    rows = []
    for item in net_debt:
        year = item.get('year')
        if not year:
            continue
        try:
            year_int = int(year)
        except (ValueError, TypeError):
            continue

        rows.append((
            inn,
            year_int,
            _to_float(item.get('short_term_loans')),
            _to_float(item.get('long_term_loans')),
            _to_float(item.get('total_debt')),
            _to_float(item.get('cash')),
            _to_float(item.get('net_debt')),
        ))
    return rows