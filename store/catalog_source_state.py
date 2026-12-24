import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from django.conf import settings
from django.utils import timezone


def source_state_path():
    return Path(os.getenv("KABAB_IRANKETAB_STATE_FILE") or settings.BASE_DIR / "logs/sync_stock_price.json")


def source_blocked_today():
    path = source_state_path()
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        raise ValueError("خواندن وضعیت محدودیت ایران‌کتاب ممکن نبود.") from None
    if not isinstance(state, dict):
        raise ValueError("وضعیت محدودیت ایران‌کتاب معتبر نیست.")
    return state.get("blocked_on") == timezone.localdate().isoformat()


def record_source_block():
    path = source_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            json.dump({"blocked_on": timezone.localdate().isoformat()}, file)
            file.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
