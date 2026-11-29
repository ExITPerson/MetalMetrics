from config.logging_config import setup_logging
from config.settings import (
    COMPANY_TABLE_NAME,
    DB_NAME,
    FINANCIALS_TABLE_NAME,
    LINK_TABLE_NAME,
    NET_DEBT_TABLE_NAME,
)
from database.crud import add_entries
from database.db import client
from src.chk.client_chk import client_chk
from src.chk.parser_chk import SearchCHK, FinancesParserCHK
from utils.prepare import prepare_company_row, prepare_link_row
from utils.saver import save_finances

logger = setup_logging("run_parser.log")


def get_existing_inns(table):
    rows = client.execute(f"SELECT DISTINCT inn FROM {DB_NAME}.{table}")
    return {r[0] for r in rows}


def get_existing_years(table):
    rows = client.execute(f"SELECT DISTINCT inn, year FROM {DB_NAME}.{table}")
    return set(rows)


async def main():
    companies = client_chk.get_data()
    logger.info("Получило компаний из API: %d", len(companies))

    existing_companies = get_existing_inns(COMPANY_TABLE_NAME)
    new_companies = [c for c in companies if (c.get("inn") or "").strip() not in existing_companies]

    add_entries(
        DB_NAME,
        COMPANY_TABLE_NAME,
        [
            "inn", "name", "status", "priority", "date_registration",
            "date_liquidation", "okved_id", "okved_name", "region_id", "region_name",
        ],
        prepare_company_row(new_companies),
    )
    logger.info("Новых компаний записано: %d", len(new_companies))

    inns = [r[0] for r in client.execute(f"SELECT inn FROM {DB_NAME}.{COMPANY_TABLE_NAME}")]
    existing_links = get_existing_inns(LINK_TABLE_NAME)

    async with SearchCHK() as searcher:
        for inn in inns:
            if inn in existing_links:
                continue

            result = await searcher.search_chk(inn)
            if not result:
                logger.warning("Ссылка не найдена для ИНН %s", inn)
                continue

            add_entries(
                DB_NAME,
                LINK_TABLE_NAME,
                ["inn", "link"],
                prepare_link_row(result),
            )
            logger.info("Найдена ссылка для ИНН %s: %s", inn, result["link"])

    links = client.execute(f"SELECT inn, link FROM {DB_NAME}.{LINK_TABLE_NAME}")
    existing_fin = get_existing_years(FINANCIALS_TABLE_NAME)
    existing_debt = get_existing_years(NET_DEBT_TABLE_NAME)

    async with FinancesParserCHK() as parser:
        for inn, link in links:
            data = await parser.parse_company(link, inn)
            if not data:
                continue

            data["financials"] = [
                f for f in data.get("financials", [])
                if (inn, int(f["year"])) not in existing_fin
            ]
            data["net_debt"] = [
                d for d in data.get("net_debt", [])
                if (inn, int(d["year"])) not in existing_debt
            ]

            fin_inserted, debt_inserted = save_finances(data)
            logger.info(
                "ИНН %s: financials +%d, net_debt +%d",
                inn, fin_inserted, debt_inserted,
            )

    logger.info("Готово")
