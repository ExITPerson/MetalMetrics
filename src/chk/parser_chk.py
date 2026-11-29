import re
import json
import random
import logging
import asyncio
from json import JSONDecodeError

from playwright.async_api import async_playwright, BrowserContext, Error

from config.logging_config import setup_logging
from config.settings import CHK_PROXIES_RAW, CHK_SEARCH_URL, CHK_COMPANY_URL
from src.chk.proxy import ProxyRotator, parse_proxy
from utils.logging_decorators import log_calls


logger = setup_logging('parser_chk.log')


class SearchCHK:

    def __init__(self):
        self._proxies = CHK_PROXIES_RAW
        self._proxy_rotator = ProxyRotator(self._proxies)
        self._playwright = None
        self._browser = None
        self._retried = 0
        self._browser_lock = asyncio.Lock()

    async def __aenter__(self):
        self._playwright = await async_playwright().start()
        self._browser = await self._playwright.chromium.launch(
            headless=True,
            args=[
                '--disable-blink-features=AutomationControlled',
                '--no-sandbox',
                '--disable-dev-shm-usage',
                '--disable-gpu',
                '--disable-web-security',
                '--disable-features=IsolateOrigins,site-per-process',
            ]
        )
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if self._browser:
            try:
                for ctx in self._browser.contexts:
                    try:
                        await ctx.close()
                    except Exception:
                        pass
            except Exception:
                pass

            try:
                await self._browser.close()
            except Exception:
                pass

        if self._playwright:
            try:
                await self._playwright.stop()
            except Exception:
                pass

    async def _ensure_browser(self):
        if self._browser is None or not self._browser.is_connected():
            logger.error("Браузер мёртв — пересоздаю")
            try:
                if self._browser:
                    await self._browser.close()
            except Exception:
                pass
            self._browser = await self._playwright.chromium.launch(
                headless=True,
                args=[
                    '--disable-blink-features=AutomationControlled',
                    '--no-sandbox',
                    '--disable-dev-shm-usage',
                    '--disable-gpu',
                ],
            )

    def _is_target_closed_error(self, e: Exception) -> bool:
        msg = str(e).lower()
        return "target page, context or browser has been closed" in msg \
            or "has been closed" in msg \
            or "browser has been closed" in msg

    @log_calls(logger=logger, level=logging.DEBUG, log_args=False, log_result=False)
    async def _create_context(self, proxy: str) -> BrowserContext:
        async with self._browser_lock:
            await self._ensure_browser()

        context = await self._browser.new_context(
            proxy=parse_proxy(proxy),
            viewport={'width': 1920, 'height': 1080},
            user_agent=(
                'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                'AppleWebKit/537.36 (KHTML, like Gecko) '
                'Chrome/126.0.0.0 Safari/537.36'
            ),
            locale='ru-RU',
            timezone_id='Europe/Moscow',
            geolocation={'latitude': 55.7558, 'longitude': 37.6173},
            permissions=['geolocation'],
            color_scheme='light',
        )

        await context.add_init_script("""
            Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
            Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});
            window.chrome = { runtime: {} };
        """)

        return context

    @log_calls(logger=logger, level=logging.DEBUG, log_args=False, log_result=False)
    async def _context_close(self, context: BrowserContext) -> None:
        try:
            await context.close()
        except Exception:
            pass

    @log_calls(logger=logger, level=logging.INFO)
    async def search_chk(self, query: str, retry_count: int = 0) -> dict | None:
        if not query or not query.strip():
            logger.warning("search_chk: пустой запрос")
            return None

        proxy = await self._proxy_rotator.get_next_proxy()
        if not proxy:
            return None

        context = None
        try:
            context = await self._create_context(proxy)
            page = await context.new_page()

            search_url = f'{CHK_SEARCH_URL}{query}'
            response = await page.goto(search_url, wait_until='domcontentloaded', timeout=30000)
            if not response or response.status >= 400:
                await self._proxy_rotator.report_fails(
                    proxy, is_blok_ip=(response.status == 429 if response else False)
                )
                return None

            await asyncio.sleep(random.uniform(4, 7))

            captcha_selectors = [
                'iframe[src*="captcha"]',
                '.captcha',
                '[class*="captcha"]',
                '[id*="captcha"]',
                'div:has-text("Подтвердите")',
            ]

            for sel in captcha_selectors:
                if await page.query_selector(sel):
                    await self._proxy_rotator.report_fails(proxy, is_blok_ip=True)
                    await self._context_close(context)
                    context = None
                    if retry_count < 2:
                        self._retried += 1
                        await asyncio.sleep(120)
                        return await self.search_chk(query, retry_count + 1)
                    return None

            content = await page.content()

            data = None
            link = None
            _RE_HREF = re.compile(r'href="([^"]+)"')

            pre_match = re.search(r'<pre>(.*?)</pre>', content, re.DOTALL)
            if pre_match:
                try:
                    data = json.loads(pre_match.group(1))
                except (JSONDecodeError, ValueError):
                    pass

            if data is None:
                try:
                    data = json.loads(content)
                except (JSONDecodeError, ValueError):
                    pass

            if isinstance(data, list) and len(data) > 0:
                first = data[0]
                if isinstance(first, dict) and 'content' in first:
                    match = _RE_HREF.search(first['content'])
                    if match:
                        link = match.group(1)

            if not link:
                links = await page.query_selector_all('a[href^="/company/"], a[href^="/ip/"]')
                if links:
                    href = await links[0].get_attribute('href')
                    if href:
                        link = href

            if link and (link.startswith('/company/') or link.startswith('/ip/')):
                await self._proxy_rotator.report_success(proxy)
                return {'link': link, 'inn': query}

            if await page.query_selector('text=/не найден|ничего не|no results/i'):
                return None

            return None

        except Exception as e:
            if self._is_target_closed_error(e):
                logger.error(f"Браузер/контекст закрыт: {e}. Пересоздаём браузер, прокси не баним.")
                async with self._browser_lock:
                    await self._ensure_browser()
                if retry_count < 2:
                    return await self.search_chk(query, retry_count + 1)
                return None

            err_str = str(e)
            is_429 = '429' in err_str or 'Too Many Requests' in err_str
            await self._proxy_rotator.report_fails(proxy, is_blok_ip=is_429)

            if is_429 and retry_count < 2:
                self._retried += 1
                await asyncio.sleep(60)
                return await self.search_chk(query, retry_count + 1)

            return None

        finally:
            if context:
                await self._context_close(context)


class FinancesParserCHK:

    def __init__(self):
        self._proxies = CHK_PROXIES_RAW
        self._proxy_rotator = ProxyRotator(self._proxies)
        self._playwright = None
        self._browser = None
        self._retried = 0
        self._browser_lock = asyncio.Lock()

    async def __aenter__(self):
        self._playwright = await async_playwright().start()
        self._browser = await self._playwright.chromium.launch(
            headless=True,
            args=[
                '--disable-blink-features=AutomationControlled',
                '--no-sandbox',
                '--disable-dev-shm-usage',
                '--disable-gpu',
                '--disable-web-security',
                '--disable-features=IsolateOrigins,site-per-process',
            ]
        )
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if self._browser:
            try:
                for ctx in self._browser.contexts:
                    try:
                        await ctx.close()
                    except Exception:
                        pass
            except Exception:
                pass

            try:
                await self._browser.close()
            except Exception:
                pass

        if self._playwright:
            try:
                await self._playwright.stop()
            except Exception:
                pass

    async def _ensure_browser(self):
        if self._browser is None or not self._browser.is_connected():
            logger.error("Браузер мёртв — пересоздаю")
            try:
                if self._browser:
                    await self._browser.close()
            except Exception:
                pass
            self._browser = await self._playwright.chromium.launch(
                headless=True,
                args=[
                    '--disable-blink-features=AutomationControlled',
                    '--no-sandbox',
                    '--disable-dev-shm-usage',
                    '--disable-gpu',
                ],
            )

    def _is_target_closed_error(self, e: Exception) -> bool:
        msg = str(e).lower()
        return "target page, context or browser has been closed" in msg \
            or "has been closed" in msg \
            or "browser has been closed" in msg

    @log_calls(logger=logger, level=logging.DEBUG, log_args=False, log_result=False)
    async def _create_context(self, proxy: str) -> BrowserContext:
        async with self._browser_lock:
            await self._ensure_browser()

        context = await self._browser.new_context(
            proxy=parse_proxy(proxy),
            viewport={'width': 1920, 'height': 1080},
            user_agent=(
                'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                'AppleWebKit/537.36 (KHTML, like Gecko) '
                'Chrome/126.0.0.0 Safari/537.36'
            ),
            locale='ru-RU',
            timezone_id='Europe/Moscow',
            geolocation={'latitude': 55.7558, 'longitude': 37.6173},
            permissions=['geolocation'],
            color_scheme='light',
        )

        await context.add_init_script("""
            Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
            Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});
            window.chrome = { runtime: {} };
        """)

        return context

    @log_calls(logger=logger, level=logging.DEBUG, log_args=False, log_result=False)
    async def _context_close(self, context: BrowserContext) -> None:
        try:
            await context.close()
        except Exception:
            pass

    @log_calls(logger=logger, level=logging.DEBUG, log_result=False)
    async def _fetch_page(self, url: str, retries: int = 3) -> str | None:
        for r in range(retries):
            proxy = await self._proxy_rotator.get_next_proxy()
            if not proxy:
                return None

            context = None
            try:
                context = await self._create_context(proxy)
                page = await context.new_page()

                await asyncio.sleep(3)

                response = await page.goto(url, wait_until='domcontentloaded', timeout=30000)

                if not response:
                    await self._proxy_rotator.report_fails(proxy, is_blok_ip=False)
                    continue

                if response.status == 429:
                    await self._proxy_rotator.report_fails(proxy, is_blok_ip=True)
                    continue

                if response.status >= 400:
                    await self._proxy_rotator.report_fails(proxy, is_blok_ip=False)
                    continue

                captcha = [
                    'iframe[src*="captcha"]',
                    '.captcha',
                    '[class*="captcha"]',
                    '[id*="captcha"]',
                    'div:has-text("Подтвердите")',
                ]

                for sel in captcha:
                    if await page.query_selector(sel):
                        await self._proxy_rotator.report_fails(proxy, is_blok_ip=True)
                        await self._context_close(context)
                        context = None
                        if r < 2:
                            self._retried += 1
                            await asyncio.sleep(120)
                            return await self._fetch_page(url, retries)
                        return None

                await asyncio.sleep(random.uniform(1, 3))

                html = await page.content()

                await self._proxy_rotator.report_success(proxy)
                return html

            except Exception as e:
                if self._is_target_closed_error(e):
                    logger.error(f"Браузер/контекст закрыт: {e}. Пересоздаём браузер, прокси не баним.")
                    async with self._browser_lock:
                        await self._ensure_browser()
                    continue

                await self._proxy_rotator.report_fails(proxy, is_blok_ip=False)

            finally:
                if context:
                    await self._context_close(context)

        return None

    @staticmethod
    def _extract_series(html: str, code: str) -> list[dict]:
        pattern = rf'if\s*\(\s*code\s*==\s*["\']{code}["\']\s*\)\s*{{?\s*var\s+series\s*=\s*\[\[(.*?)\]\]'
        match = re.search(pattern, html, re.DOTALL)
        if not match:
            return []

        parse = re.findall(
            r'\{\s*meta:\s*["\']([^"\']*)["\']\s*,\s*value:\s*["\']([^"\']*)["\']\s*\}',
            match.group(1),
        )
        return [{'meta': m, 'value': v} for m, v in parse]

    @staticmethod
    def _find_object_end(html: str, start_idx: int) -> int:
        depth = 0
        in_string = False
        escape = False

        for i in range(start_idx, len(html)):
            ch = html[i]
            if escape:
                escape = False
                continue
            if ch == '\\':
                escape = True
                continue
            if ch == '"':
                in_string = not in_string
                continue
            if in_string:
                continue
            if ch == '{':
                depth += 1
            elif ch == '}':
                depth -= 1
                if depth == 0:
                    return i + 1
        return -1

    @log_calls(logger=logger, level=logging.DEBUG, log_result=False)
    def extract_financial(self, html: str) -> list[dict]:
        labels_match = re.search(r'(?:var|const)\s+labels\s*=\s*\[(.*?)\];', html)
        if not labels_match:
            return []

        years = re.findall(r'["\'](\d{4})["\']', labels_match.group(1))
        revenue_series = self._extract_series(html, '2110')
        profit_series = self._extract_series(html, '2400')

        if not revenue_series and not profit_series:
            return []

        result = []
        for i, year in enumerate(years):
            revenue = revenue_series[i] if i < len(revenue_series) else {'meta': '', 'value': ''}
            profit = profit_series[i] if i < len(profit_series) else {'meta': '', 'value': ''}
            result.append({
                'year': year,
                'revenue_text': revenue['meta'],
                'revenue_value': revenue['value'],
                'profit_text': profit['meta'],
                'profit_value': profit['value'],
            })
        return result

    @log_calls(logger=logger, level=logging.DEBUG, log_result=False)
    def extract_extended_statement_data(self, html_content: str) -> dict:
        marker = "extendedStatementData:"
        start_idx = html_content.find(marker)
        if start_idx == -1:
            return {}

        start_idx += len(marker)
        while start_idx < len(html_content) and html_content[start_idx] in ' \t\n\r':
            start_idx += 1

        if start_idx >= len(html_content) or html_content[start_idx] != '{':
            return {}

        end_idx = self._find_object_end(html_content, start_idx)
        if end_idx == -1:
            return {}

        raw_json = html_content[start_idx:end_idx]
        try:
            return json.loads(raw_json)
        except json.JSONDecodeError:
            return {}

    @staticmethod
    def _extract_company_id(company_url: str) -> str:
        company_url = re.sub(r'/finances.*$', '', company_url.rstrip("/"))
        match = re.search(r'/company/[^/]*?-(\d+)$', company_url)
        if not match:
            match = re.search(r'/company/(\d+)$', company_url)
        if not match:
            raise ValueError(f'Не удалось извлечь ID: {company_url}')
        return match.group(1)

    @log_calls(logger=logger, level=logging.DEBUG, log_result=False)
    def extract_statement_data(self, html_content: str) -> dict:
        marker = "statementData:"
        start_idx = html_content.find(marker)
        if start_idx == -1:
            return {}

        start_idx += len(marker)
        while start_idx < len(html_content) and html_content[start_idx] in ' \t\n\r':
            start_idx += 1

        if start_idx >= len(html_content) or html_content[start_idx] != '{':
            return {}

        end_idx = self._find_object_end(html_content, start_idx)
        if end_idx == -1:
            return {}

        raw_json = html_content[start_idx:end_idx]
        try:
            return json.loads(raw_json)
        except json.JSONDecodeError:
            return {}

    @log_calls(logger=logger, level=logging.DEBUG, log_result=False)
    def extract_and_calculate_net_debt(self, html_content: str) -> list[dict]:
        extended = self.extract_extended_statement_data(html_content)
        flat = self.extract_statement_data(html_content)

        result_by_year: dict[str, dict] = {}

        def get_val_from_extended(year_data: dict, code: str) -> float:
            if code in year_data and isinstance(year_data[code], dict):
                val = year_data[code].get('СумОтч', 0)
                if isinstance(val, (int, float)):
                    return val * 1000
            return 0

        def get_val_from_flat(year_data: dict, code: str) -> float:
            val = year_data.get(code, 0)
            if isinstance(val, (int, float)):
                return val * 1000
            return 0

        for year, year_data in extended.items():
            if not isinstance(year_data, dict):
                continue

            short_term = get_val_from_extended(year_data, '1510')
            long_term = get_val_from_extended(year_data, '1410')
            cash = get_val_from_extended(year_data, '1250')
            total_debt = short_term + long_term

            result_by_year[year] = {
                'year': year,
                'short_term_loans': short_term,
                'long_term_loans': long_term,
                'total_debt': total_debt,
                'cash': cash,
                'net_debt': total_debt - cash,
            }

        for year, year_data in flat.items():
            if year in result_by_year:
                continue
            if not isinstance(year_data, dict):
                continue

            short_term = get_val_from_flat(year_data, '1510')
            long_term = get_val_from_flat(year_data, '1410')
            cash = get_val_from_flat(year_data, '1250')

            if short_term == 0 and long_term == 0 and cash == 0:
                continue

            total_debt = short_term + long_term
            result_by_year[year] = {
                'year': year,
                'short_term_loans': short_term,
                'long_term_loans': long_term,
                'total_debt': total_debt,
                'cash': cash,
                'net_debt': total_debt - cash,
            }

        return sorted(result_by_year.values(), key=lambda x: x['year'])

    @log_calls(logger=logger, level=logging.INFO, log_result=False)
    async def parse_company(self, company_url: str, inn: str) -> dict:
        company_id = self._extract_company_id(company_url)

        finance_url = f'{CHK_COMPANY_URL}/company/{company_id}/finances'
        accounting_url = f'{CHK_COMPANY_URL}/company/{company_id}/finances/accounting'

        finance_html = await self._fetch_page(finance_url)
        accounting_html = await self._fetch_page(accounting_url)

        financials = self.extract_financial(finance_html) if finance_html else []
        net_debt = self.extract_and_calculate_net_debt(accounting_html) if accounting_html else []

        return {
            'inn': inn,
            'financials': financials,
            'net_debt': net_debt,
        }