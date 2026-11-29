import asyncio
import logging
import sys
import time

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

_console = logging.StreamHandler(sys.stdout)
_console.setLevel(logging.INFO)
_console.setFormatter(logging.Formatter("%(asctime)s | %(levelname)-8s | %(message)s", "%H:%M:%S"))
logging.getLogger().addHandler(_console)

CONCURRENCY = 3


def get_existing_inns(table):
    rows = client.execute(f"SELECT DISTINCT inn FROM {DB_NAME}.{table}")
    return {r[0] for r in rows}


def get_existing_years(table):
    rows = client.execute(f"SELECT DISTINCT inn, year FROM {DB_NAME}.{table}")
    return set(rows)


def _progress(stage, current, total, started):
    elapsed = time.time() - started
    pct = current / total * 100 if total else 100
    speed = current / elapsed if elapsed > 0 else 0
    eta = (total - current) / speed if speed > 0 else 0
    logger.info(
        "[%s] %d/%d (%.1f%%) | прошло: %.1fс | скорость: %.2f/с | осталось: %.1fс",
        stage, current, total, pct, elapsed, speed, eta,
    )


async def stage_companies(stage_started):
    companies = await asyncio.to_thread(client_chk.get_data)
    logger.info("Получено компаний из API: %d (%.1fс)", len(companies), time.time() - stage_started)

    existing_companies = await asyncio.to_thread(get_existing_inns, COMPANY_TABLE_NAME)
    new_companies = [
        c for c in companies
        if (c.get("inn") or "").strip() and (c.get("inn") or "").strip() not in existing_companies
    ]

    if new_companies:
        await asyncio.to_thread(
            add_entries,
            DB_NAME,
            COMPANY_TABLE_NAME,
            [
                "inn", "name", "status", "priority", "date_registration",
                "date_liquidation", "okved_id", "okved_name", "region_id", "region_name",
            ],
            prepare_company_row(new_companies),
        )

    logger.info(
        "Стадия 1/3 завершена: новых компаний %d (%.1fс)",
        len(new_companies), time.time() - stage_started,
    )
    return len(new_companies)


async def stage_links(pending_inns, concurrency, stage_started):
    sem = asyncio.Semaphore(concurrency)
    counter = {"done": 0, "found": 0}
    lock = asyncio.Lock()

    async with SearchCHK() as searcher:
        async def worker(inn):
            async with sem:
                try:
                    result = await searcher.search_chk(inn)
                except Exception:
                    logger.exception("Ошибка search_chk для ИНН %s", inn)
                    result = None

                if result:
                    try:
                        await asyncio.to_thread(
                            add_entries,
                            DB_NAME,
                            LINK_TABLE_NAME,
                            ["inn", "link"],
                            prepare_link_row(result),
                        )
                        logger.info("Найдена ссылка для ИНН %s: %s", inn, result["link"])
                        async with lock:
                            counter["found"] += 1
                    except Exception:
                        logger.exception("Не удалось сохранить ссылку для ИНН %s", inn)
                else:
                    logger.warning("Ссылка не найдена для ИНН %s", inn)

                async with lock:
                    counter["done"] += 1
                    _progress("Стадия 2/3", counter["done"], len(pending_inns), stage_started)

        await asyncio.gather(*(worker(inn) for inn in pending_inns))

    return counter["found"]


async def stage_finances(links, existing_fin, existing_debt, concurrency, stage_started):
    sem = asyncio.Semaphore(concurrency)
    counter = {"done": 0, "fin": 0, "debt": 0}
    lock = asyncio.Lock()

    async with FinancesParserCHK() as parser:
        async def worker(inn, link):
            async with sem:
                try:
                    data = await parser.parse_company(link, inn)
                except Exception:
                    logger.exception("Ошибка parse_company для ИНН %s", inn)
                    data = None

                if not data:
                    async with lock:
                        counter["done"] += 1
                        _progress("Стадия 3/3", counter["done"], len(links), stage_started)
                    return

                data["financials"] = [
                    f for f in data.get("financials", [])
                    if (inn, int(f["year"])) not in existing_fin
                ]
                data["net_debt"] = [
                    d for d in data.get("net_debt", [])
                    if (inn, int(d["year"])) not in existing_debt
                ]

                try:
                    fin_inserted, debt_inserted = await asyncio.to_thread(save_finances, data)
                except Exception:
                    logger.exception("Не удалось сохранить финансы для ИНН %s", inn)
                    fin_inserted, debt_inserted = 0, 0

                logger.info(
                    "ИНН %s: financials +%d, net_debt +%d",
                    inn, fin_inserted, debt_inserted,
                )
                async with lock:
                    counter["fin"] += fin_inserted
                    counter["debt"] += debt_inserted
                    counter["done"] += 1
                    _progress("Стадия 3/3", counter["done"], len(links), stage_started)

        await asyncio.gather(*(worker(inn, link) for inn, link in links))

    return counter["fin"], counter["debt"]


async def main():
    total_started = time.time()
    #
    # logger.info("=== Стадия 1/3: загрузка компаний из API ===")
    # stage_started = time.time()
    # try:
    #     new_count = await stage_companies(stage_started)
    # except Exception:
    #     logger.exception("Стадия 1/3 упала")
    #     new_count = 0
    # logger.info("Стадия 1/3 завершена: новых компаний %d (%.1fс)", new_count, time.time() - stage_started)

    logger.info("=== Стадия 2/3: поиск ссылок на карточки компаний ===")
    stage_started = time.time()
    inns = await asyncio.to_thread(
        lambda: [r[0] for r in client.execute(f"SELECT inn FROM {DB_NAME}.{COMPANY_TABLE_NAME}")]
    )
    existing_links = await asyncio.to_thread(get_existing_inns, LINK_TABLE_NAME)
    pending_inns = [inn for inn in inns if inn and inn.strip() and inn not in existing_links]

    logger.info(
        "Стадия 2/3: всего ИНН %d, уже со ссылкой %d, к обработке %d, concurrency=%d",
        len(inns), len(existing_links), len(pending_inns), CONCURRENCY,
    )

    found_links = await stage_links(pending_inns, CONCURRENCY, stage_started)
    logger.info(
        "Стадия 2/3 завершена: найдено ссылок %d из %d (%.1fс)",
        found_links, len(pending_inns), time.time() - stage_started,
    )

    logger.info("=== Стадия 3/3: парсинг финансов и чистого долга ===")
    stage_started = time.time()
    links = await asyncio.to_thread(
        lambda: client.execute(f"SELECT inn, link FROM {DB_NAME}.{LINK_TABLE_NAME}")
    )
    existing_fin = await asyncio.to_thread(get_existing_years, FINANCIALS_TABLE_NAME)
    existing_debt = await asyncio.to_thread(get_existing_years, NET_DEBT_TABLE_NAME)

    logger.info("Стадия 3/3: компаний к обработке %d, concurrency=%d", len(links), CONCURRENCY)

    total_fin, total_debt = await stage_finances(
        links, existing_fin, existing_debt, CONCURRENCY, stage_started,
    )
    logger.info(
        "Стадия 3/3 завершена: financials +%d, net_debt +%d (%.1fс)",
        total_fin, total_debt, time.time() - stage_started,
    )

    logger.info("=== Готово. Общее время: %.1fс ===", time.time() - total_started)


if __name__ == "__main__":
    asyncio.run(main())