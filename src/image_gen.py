# Kulsh GPT | генерация и редактирование изображений через relay.fast.
# Модель и провайдер нигде не показываются пользователю.
#
# Модели и цены взяты с https://relay.fast/pricing (проверено 2026-12-23).
# Модели с суффиксами -2k / -4k намеренно не включены.
# Рубли считаются чуть дороже закупки: $1 = USD_TO_RUB (90 ₽), сверху небольшая
# наценка. 0.36 ₽ → 0.50 ₽, 0.90 ₽ → 1 ₽, 1.80 ₽ → 2 ₽, 3.60 ₽ → 4 ₽, 5.40 ₽ → 6 ₽.

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import random
import re
from collections import deque
from typing import Any, Awaitable, Callable

import aiohttp

from src.util import (
    DATA_DIR,
    IMAGE_USAGE_FILE,
    RELAY_API_BASE,
    RELAY_FAST_API_KEY,
    logger,
    msk_now,
    split_plain_marker_prompt,
)

# Бесплатных невекторных (не !draw) картинок в день на пользователя.
IMAGE_DAILY_LIMIT = 6
# Оставлено для совместимости со старыми импортами/конфигами.
IMAGE_WEEKLY_LIMIT = IMAGE_DAILY_LIMIT
IMAGE_API_BASE = RELAY_API_BASE
# Модель по умолчанию / бесплатная модель.
IMAGE_MODEL = "gpt-image-2.5-flare"
FREE_IMAGE_MODEL = IMAGE_MODEL

# Каталог моделей relay.fast. usd — цена relay.fast за картинку, rub — наша
# цена в рублях (чуть выше закупки). edit — поддерживает ли /images/edits,
# size — принимает ли параметр size, quality — принимает ли quality.
IMAGE_MODELS: dict[str, dict[str, Any]] = {
    "gpt-image-2.5-flare": {
        "label": "GPT Image 2.5 Flare", "usd": 0.004, "rub": 0.50,
        "edit": True, "size": True, "quality": True,
    },
    "gpt-image-2.5": {
        "label": "GPT Image 2.5", "usd": 0.004, "rub": 0.50,
        "edit": True, "size": True, "quality": True,
    },
    "gpt-image-2.5-sunburst": {
        "label": "GPT Image 2.5 Sunburst", "usd": 0.004, "rub": 0.50,
        "edit": True, "size": True, "quality": True,
    },
    "gpt-image-2.6": {
        "label": "GPT Image 2.6", "usd": 0.01, "rub": 1.00,
        "edit": True, "size": True, "quality": True,
    },
    "gpt-image-2.6-flare": {
        "label": "GPT Image 2.6 Flare", "usd": 0.004, "rub": 0.50,
        "edit": True, "size": True, "quality": True,
    },
    "gpt-image-2.6-sunburst": {
        "label": "GPT Image 2.6 Sunburst", "usd": 0.004, "rub": 0.50,
        "edit": True, "size": True, "quality": True,
    },
    "gpt-image-2": {
        "label": "GPT Image 2", "usd": 0.004, "rub": 0.50,
        "edit": True, "size": True, "quality": True,
    },
    "gemini-nano-banana-2.1": {
        "label": "Gemini Nano Banana 2.1", "usd": 0.02, "rub": 2.00,
        "edit": True, "size": True, "quality": False,
    },
    "gemini-nano-banana-3": {
        "label": "Gemini Nano Banana 3", "usd": 0.06, "rub": 6.00,
        "edit": True, "size": True, "quality": False,
    },
    "grok-imagine-image-2.0": {
        "label": "Grok Imagine Image 2.0", "usd": 0.04, "rub": 4.00,
        "edit": False, "size": False, "quality": False,
    },
}
IMAGE_MODEL_IDS: tuple[str, ...] = tuple(IMAGE_MODELS)
IMAGE_MODEL_CHOICES: tuple[str, ...] = ("auto", *IMAGE_MODEL_IDS, "paint")

# Старые названия из прежней версии — для совместимости конфигов.
LEGACY_IMAGE_CHOICES = {
    "flare": "gpt-image-2.5-flare",
    "sunburst": "gpt-image-2.5-sunburst",
}

IMAGE_MODEL_LABELS: dict[str, dict[str, str]] = {
    "ru": {
        "auto": "🎲 Авто",
        "paint": "Kulsh (SVG)",
        **{mid: str(meta["label"]) for mid, meta in IMAGE_MODELS.items()},
    },
    "en": {
        "auto": "🎲 Auto",
        "paint": "Kulsh (SVG)",
        **{mid: str(meta["label"]) for mid, meta in IMAGE_MODELS.items()},
    },
}


def _image_hints(lang: str) -> dict[str, str]:
    ru = lang == "ru"
    hints: dict[str, str] = {
        "auto": (
            f"{IMAGE_DAILY_LIMIT} бесплатных в день на Flare, потом от 0.50 ₽"
            if ru else
            f"{IMAGE_DAILY_LIMIT} free per day on Flare, then from 0.50 ₽"
        ),
        "paint": (
            "бесплатно, векторный рендер текстовой моделью"
            if ru else
            "free, vector render by a text model"
        ),
    }
    for mid, meta in IMAGE_MODELS.items():
        price = float(meta["rub"])
        if mid == FREE_IMAGE_MODEL:
            hints[mid] = (
                f"{IMAGE_DAILY_LIMIT} бесплатных в день, потом {price:.2f} ₽"
                if ru else
                f"{IMAGE_DAILY_LIMIT} free per day, then {price:.2f} ₽"
            )
        else:
            hints[mid] = (
                f"{price:.2f} ₽ за картинку"
                if ru else
                f"{price:.2f} ₽ per image"
            )
    return hints


IMAGE_MODEL_HINTS: dict[str, dict[str, str]] = {
    "ru": _image_hints("ru"),
    "en": _image_hints("en"),
}


def normalize_image_choice(choice: str | None) -> str:
    value = str(choice or "auto").strip().lower()
    value = LEGACY_IMAGE_CHOICES.get(value, value)
    if value not in IMAGE_MODEL_CHOICES:
        return "auto"
    return value


def image_model_label(choice: str | None, lang: str = "ru") -> str:
    labels = IMAGE_MODEL_LABELS.get(lang, IMAGE_MODEL_LABELS["ru"])
    value = normalize_image_choice(choice)
    return labels.get(value, labels["auto"])


def resolve_image_model(choice: str | None, *, has_refs: bool = False) -> str:
    """Какую модель реально дёргать для выбранного пункта настроек."""
    value = normalize_image_choice(choice)
    if value in ("auto", "paint"):
        return FREE_IMAGE_MODEL
    meta = IMAGE_MODELS.get(value)
    if meta is None:
        return FREE_IMAGE_MODEL
    # Если приложены референсы, а модель не умеет edits — берём бесплатную
    # Flare (она умеет), чтобы правка не упала в 400.
    if has_refs and not meta.get("edit"):
        return FREE_IMAGE_MODEL
    return value


def image_model_price_rub(choice: str) -> float:
    model = resolve_image_model(choice)
    return float(IMAGE_MODELS.get(model, {}).get("rub", 0.5))


# Усилие → параметры запроса к провайдеру изображений.
IMAGE_EFFORT_QUALITY = {
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "high",
    "max": "high",
}

# Внутренние фразы для сообщения прогресса. Ровно 10, строчными буквами,
# простая разговорная речь без переигрывания.
PROGRESS_PHRASES = (
    "рисую...",
    "ща нарисую...",
    "малюю...",
    "колдую над картинкой...",
    "собираю изображение...",
    "пиксели гоняю...",
    "делаю картинку...",
    "творю...",
    "химичу с картинкой...",
    "рисую по-нормальному...",
)

_image_usage: dict[str, dict[str, Any]] = {}
_generated_images: dict[str, deque[dict[str, Any]]] = {}
_image_locks: dict[str, asyncio.Lock] = {}


def image_cost(platform: str, user_id: int, choice: str, *, has_refs: bool = False) -> float:
    """Сколько стоит картинка: 0 — бесплатная квота, иначе рубли."""
    value = normalize_image_choice(choice)
    if value == "paint":
        return 0.0
    model = resolve_image_model(value, has_refs=has_refs)
    if model == FREE_IMAGE_MODEL and image_remaining(platform, user_id) > 0:
        return 0.0
    return float(IMAGE_MODELS.get(model, {}).get("rub", 0.5))


def image_can_generate(platform: str, user_id: int, choice: str, *, has_refs: bool = False) -> bool:
    from src.billing import get_balance
    value = normalize_image_choice(choice)
    if value == "paint":
        return False
    cost = image_cost(platform, user_id, value, has_refs=has_refs)
    if cost <= 0:
        return True
    return get_balance(platform, user_id) + 1e-9 >= cost


async def generate_for_user(platform: str, user_id: int, choice: str, spec: dict[str, Any],
                            refs: list[bytes] | None = None,
                            progress_cb: Callable[[int], Awaitable[None]] | None = None,
                            effort: str = "medium") -> bytes | None:
    from src.billing import add_credit, charge_balance
    value = normalize_image_choice(choice)
    model = resolve_image_model(value, has_refs=bool(refs))
    cost = image_cost(platform, user_id, value, has_refs=bool(refs))
    async with _image_locks.setdefault(_usage_key(platform, user_id), asyncio.Lock()):
        if cost and not charge_balance(platform, user_id, cost, note=f"image:{model}"):
            raise RuntimeError("insufficient image balance")
        success = False
        try:
            result = await generate_image(spec, refs, progress_cb, model=model, effort=effort)
            success = bool(result)
            if success and cost <= 0 and model == FREE_IMAGE_MODEL:
                consume_image(platform, user_id)
            return result
        finally:
            if cost and not success:
                add_credit(platform, user_id, cost, note=f"image refund:{model}")


def _load_usage() -> None:
    global _image_usage
    if not os.path.exists(IMAGE_USAGE_FILE):
        return
    try:
        with open(IMAGE_USAGE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            _image_usage = {str(k): v for k, v in data.items() if isinstance(v, dict)}
    except Exception as e:
        logger.warning(f"image_usage load: {e}")


def _save_usage() -> None:
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(IMAGE_USAGE_FILE, "w", encoding="utf-8") as f:
            json.dump(_image_usage, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.warning(f"image_usage save: {e}")


def _day_key() -> str:
    # Дата по Москве: лимит сбрасывается в полночь МСК.
    return msk_now().strftime("%Y-%m-%d")


def _usage_key(platform: str, user_id: int) -> str:
    return f"{platform}_{user_id}"


def image_used(platform: str, user_id: int) -> int:
    if not user_id:
        return 0
    entry = _image_usage.get(_usage_key(platform, user_id))
    if not entry or entry.get("day") != _day_key():
        return 0
    try:
        return max(0, int(entry.get("used", 0)))
    except (TypeError, ValueError):
        return 0


def image_remaining(platform: str, user_id: int) -> int:
    return max(0, IMAGE_DAILY_LIMIT - image_used(platform, user_id))


def consume_image(platform: str, user_id: int) -> bool:
    """Списать одну бесплатную генерацию. Вызывать только после успеха."""
    if not user_id:
        return True
    key = _usage_key(platform, user_id)
    used = image_used(platform, user_id)
    if used >= IMAGE_DAILY_LIMIT:
        return False
    _image_usage[key] = {"day": _day_key(), "used": used + 1}
    _save_usage()
    return True


def random_progress_phrase() -> str:
    return random.choice(PROGRESS_PHRASES)


def remember_generated_image(chat_key: str, data: bytes, mime: str = "image/png",
                             message_id: int | None = None) -> None:
    if not data:
        return
    bucket = _generated_images.get(chat_key)
    if bucket is None:
        bucket = deque(maxlen=12)
        _generated_images[chat_key] = bucket
    bucket.append({"data": data, "mime": mime, "message_id": message_id})


def recent_generated_images(chat_key: str, limit: int = 4) -> list[bytes]:
    bucket = _generated_images.get(chat_key)
    if not bucket:
        return []
    return [item["data"] for item in list(bucket)[-limit:]][::-1]


def image_extension(data: bytes) -> str:
    """Расширение по магическим байтам — relay может вернуть jpeg/webp."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    return ".png"


def image_mime_for(data: bytes, default: str = "image/png") -> str:
    ext = image_extension(data)
    return {
        ".png": "image/png", ".jpg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif",
    }.get(ext, default)


def dedupe_refs(refs: list[bytes], limit: int = 4) -> list[bytes]:
    out: list[bytes] = []
    seen: set[int] = set()
    for raw in refs:
        if not raw:
            continue
        # Быстрый отпечаток без лишнего хеширования больших файлов.
        marker = hash(raw[:1024]) ^ len(raw)
        if marker in seen:
            continue
        seen.add(marker)
        out.append(raw)
    return out[:limit]


_IMAGE_RE = re.compile(r"!image\b", re.IGNORECASE)


def extract_image_parts(text: str) -> tuple[dict[str, Any] | None, str, str]:
    """Возвращает (spec, before_text, after_text) для блока !image."""
    if not text:
        return None, "", ""
    m = _IMAGE_RE.search(text)
    if not m:
        return None, "", ""
    before = text[:m.start()].strip()
    rest = text[m.end():].lstrip()
    block = re.match(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", rest, re.IGNORECASE)
    spec_text = ""
    consumed = 0
    if block:
        spec_text = block.group(1)
        consumed = block.end()
    else:
        start = rest.find("{")
        end = rest.rfind("}")
        if start != -1 and end > start:
            spec_text = rest[start:end + 1]
            consumed = end + 1
    if not spec_text:
        # Модель иногда пишет «!image кот в космосе» без JSON — не отправляем
        # это текстом пользователю, а берём как prompt.
        prompt_plain, after_plain = split_plain_marker_prompt(rest)
        if len(prompt_plain) >= 3:
            return {"prompt": prompt_plain[:4000]}, before, after_plain
        return None, "", ""
    try:
        spec = json.loads(spec_text)
    except Exception:
        return None, "", ""
    if not isinstance(spec, dict):
        return None, "", ""
    after = rest[consumed:].strip()
    return spec, before, after


def _size_for(spec: dict[str, Any], model: str) -> str | None:
    meta = IMAGE_MODELS.get(model, {})
    if not meta.get("size", True):
        return None
    raw_size = str(spec.get("size") or "").strip().lower()
    if re.fullmatch(r"\d{3,4}x\d{3,4}", raw_size):
        return raw_size
    ratio = str(spec.get("aspect_ratio") or spec.get("ratio") or "").strip()
    return {
        "1:1": "1024x1024",
        "16:9": "1536x1024",
        "9:16": "1024x1536",
        "4:3": "1536x1024",
        "3:4": "1024x1536",
        "3:2": "1536x1024",
        "2:3": "1024x1536",
    }.get(ratio, "1024x1024")


def _image_from_json(payload: Any) -> tuple[str | None, str | None]:
    """Достаёт base64 или url из ответа провайдера."""
    if not isinstance(payload, dict):
        return None, None
    item: Any = None
    for key in ("data", "images", "output", "result"):
        raw = payload.get(key)
        if isinstance(raw, list) and raw:
            item = raw[0]
            break
        if isinstance(raw, dict):
            item = raw
            break
        if isinstance(raw, str):
            item = raw
            break
    if isinstance(item, str):
        if item.startswith("http"):
            return None, item
        return item, None
    if not isinstance(item, dict):
        return None, None
    b64 = item.get("b64_json") or item.get("b64") or item.get("image_base64") or item.get("base64")
    url = item.get("url") or item.get("image_url")
    return (str(b64) if b64 else None), (str(url) if url else None)


async def _download_image(url: str) -> bytes | None:
    try:
        timeout = aiohttp.ClientTimeout(total=90, sock_connect=20, sock_read=90)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url) as resp:
                if resp.status != 200:
                    logger.warning(f"image download status={resp.status}")
                    return None
                return await resp.read()
    except Exception as e:
        logger.warning(f"image download fail: {e}")
        return None


async def _ticker(progress_cb: Callable[[int], Awaitable[None]] | None) -> None:
    pct = 4
    while True:
        await asyncio.sleep(2)
        if pct >= 95:
            continue
        pct = min(95, pct + random.randint(4, 9))
        if progress_cb:
            try:
                await progress_cb(pct)
            except Exception:
                pass


def _parse_image_response(status: int, body: str) -> Any:
    """relay.fast может прислать JSON с ведущими переводами строк и с error
    внутри ответа 200 — разбираем аккуратно."""
    text = (body or "").lstrip("\r\n\t ")
    try:
        payload = json.loads(text)
    except Exception:
        logger.warning(f"image provider bad json status={status}: {text[:300]}")
        raise RuntimeError("image provider returned invalid response")
    if isinstance(payload, dict) and payload.get("error"):
        err = payload.get("error")
        code = err.get("code") if isinstance(err, dict) else ""
        logger.warning(f"image provider error status={status}: {str(err)[:400]}")
        raise RuntimeError(f"image provider error {code}".strip())
    if status != 200:
        logger.warning(f"image provider status={status}: {text[:400]}")
        raise RuntimeError("image provider rejected the request")
    return payload


async def generate_image(
    spec: dict[str, Any],
    refs: list[bytes] | None = None,
    progress_cb: Callable[[int], Awaitable[None]] | None = None,
    model: str = IMAGE_MODEL,
    effort: str = "medium",
) -> bytes | None:
    """Генерирует или редактирует изображение через relay.fast."""
    if not RELAY_FAST_API_KEY:
        raise RuntimeError("image provider key is missing")

    meta = IMAGE_MODELS.get(model, {})
    prompt = str(spec.get("prompt") or spec.get("description") or "").strip()
    if not prompt:
        raise RuntimeError("empty image prompt")
    prompt = prompt[:4000]
    size = _size_for(spec, model)
    quality = IMAGE_EFFORT_QUALITY.get(str(effort or "medium").lower(), "medium")
    images = dedupe_refs(list(refs or []), limit=4)

    ticker_task: asyncio.Task[None] | None = None
    if progress_cb:
        ticker_task = asyncio.create_task(_ticker(progress_cb))

    headers = {"Authorization": f"Bearer {RELAY_FAST_API_KEY}"}
    timeout = aiohttp.ClientTimeout(total=300, sock_connect=20, sock_read=300)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            if images:
                form = aiohttp.FormData()
                form.add_field("model", model)
                form.add_field("prompt", prompt)
                form.add_field("n", "1")
                if size:
                    form.add_field("size", size)
                if meta.get("quality"):
                    form.add_field("quality", quality)
                field = "image" if len(images) == 1 else "image[]"
                for idx, raw in enumerate(images):
                    form.add_field(
                        field, raw,
                        filename=f"ref{idx}{image_extension(raw)}",
                        content_type=image_mime_for(raw),
                    )
                async with session.post(
                    f"{IMAGE_API_BASE}/images/edits",
                    data=form, headers=headers,
                ) as resp:
                    body = await resp.text()
                    status = resp.status
            else:
                payload_req: dict[str, Any] = {
                    "model": model,
                    "prompt": prompt,
                    "n": 1,
                }
                if size:
                    payload_req["size"] = size
                if meta.get("quality"):
                    payload_req["quality"] = quality
                async with session.post(
                    f"{IMAGE_API_BASE}/images/generations",
                    json=payload_req, headers=headers,
                ) as resp:
                    body = await resp.text()
                    status = resp.status
    finally:
        if ticker_task:
            ticker_task.cancel()
            try:
                await ticker_task
            except (asyncio.CancelledError, Exception):
                pass

    payload = _parse_image_response(status, body)
    b64, url = _image_from_json(payload)
    if b64:
        try:
            return base64.b64decode(b64, validate=False)
        except Exception as e:
            logger.warning(f"image b64 decode: {e}")
            return None
    if url:
        return await _download_image(url)
    logger.warning("image provider returned no image")
    return None


# Загружаем состояние при импорте.
_load_usage()
