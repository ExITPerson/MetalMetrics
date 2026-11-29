from database.crud import add_entries
from utils.prepare import prepare_net_debt_rows, prepare_financials_rows


def save_finances(data: dict) -> tuple[int, int]:
    """ Сохраняет результат в две таблицы """
    inn = data.get('inn')

    fin_cols = [
        'inn', 'year', 'revenue_value', 'revenue_text',
        'profit_value', 'profit_text',
    ]
    fin_rows = prepare_financials_rows(data)

    fin_inserted = 0
    if fin_rows:
        fin_inserted = add_entries(
            db_name='metal_metrics',
            table_name='financials',
            columns=fin_cols,
            rows=fin_rows,
        )

    debt_cols = [
        'inn', 'year', 'short_term_loans', 'long_term_loans',
        'total_debt', 'cash', 'net_debt',
    ]
    debt_rows = prepare_net_debt_rows(data)

    debt_inserted = 0
    if debt_rows:
        debt_inserted = add_entries(
            db_name='metal_metrics',
            table_name='net_debt',
            columns=debt_cols,
            rows=debt_rows,
        )

    return fin_inserted, debt_inserted