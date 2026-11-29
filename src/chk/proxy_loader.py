import json
from pathlib import Path
from urllib.parse import quote

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PROXY_FILE = PROJECT_ROOT / "data" / "proxy.json"


def load_proxies_from_json(path: Path = PROXY_FILE) -> list[str]:
    """Читает data/proxy.json и возвращает список строк http://USER:PASS@HOST:PORT."""
    if not path.exists():
        raise FileNotFoundError(f"Файл прокси не найден: {path}")

    with path.open("r", encoding="utf-8") as f:
        raw = json.load(f)

    if not isinstance(raw, list):
        raise ValueError(f"Ожидался список, получено: {type(raw)}")

    proxies: list[str] = []
    for item in raw:
        if isinstance(item, str):
            proxies.append(item.strip())
            continue
        if not isinstance(item, dict):
            continue

        proto = item.get("protocol", "http")
        host = item.get("host")
        port = item.get("port")
        user = item.get("username")
        pw = item.get("password")

        if not host or not port:
            continue

        if user and pw:
            proxies.append(
                f"{proto}://{quote(str(user), safe='')}:{quote(str(pw), safe='')}@{host}:{port}"
            )
        else:
            proxies.append(f"{proto}://{host}:{port}")

    if not proxies:
        raise ValueError(f"Не удалось извлечь ни одной прокси из {path}")

    return proxies