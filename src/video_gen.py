# Kulsh GPT | генерация видео через relay.fast.
#
# Документация: https://relay.fast/reference/api.md (раздел video).
# Цены relay.fast (2026-12-23) и наша наценка за каждую секунду:
#   happywan                $0.013/сек = 1.17 ₽  → 2 ₽/сек (наценка 0.83 ₽)
#   muse-video-2.0          $0.024/сек = 2.16 ₽  → 3 ₽/сек (наценка 0.84 ₽)
#   grok-imagine-video-1.5  $0.036/сек = 3.24 ₽  → 4 ₽/сек (наценка 0.76 ₽)
# Наценка к каждой секунде меньше/равна 1 ₽.
# Бесплатно: одно видео в неделю на happywan.

from __future__ import annotations

import asyncio
import json
import os
import re
from typing import Any, Awaitable, Callable

import aiohttp

from src.util import (
    DATA_DIR,
    RELAY_API_BASE,
    RELAY_FAST_API_KEY,
    VIDEO_USAGE_FILE,
    logger,
    msk_now,
    split_plain_marker_prompt,
)

VIDEO_FREE_WEEKLY_LIMIT = 1
VIDEO_FREE_MODEL = "happywan"

VIDEO_MODELS: dict[str, dict[str, Any]] = {
    "happywan": {
        "label": "HappyWan",
        "usd_per_sec": 0.013,
        "rub_per_sec": 2.0,
        "min_seconds": 5,
        "max_seconds": 10,
        "seconds": (5, 10),
        "default_seconds": 5,
        "aspects": ("16:9", "9:16"),
        "input_image": False,
        "input_video": False,
        "note_ru": "720p со звуком, только текст",
        "note_en": "720p with sound, text only",
    },
    "muse-video-2.0": {
        "label": "Muse Video 2.0",
        "usd_per_sec": 0.024,
        "rub_per_sec": 3.0,
        "min_seconds": 4,
        "max_seconds": 15,
        "seconds": (5, 10),
        "default_seconds": 5,
        "aspects": ("16:9", "9:16"),
        "input_image": False,
        "input_video": False,
        "note_ru": "720p со звуком, только текст",
        "note_en": "720p with sound, text only",
    },
    "grok-imagine-video-1.5": {
        "label": "Grok Imagine Video 1.5",
        "usd_per_sec": 0.036,
        "rub_per_sec": 4.0,
        "min_seconds": 6,
        "max_seconds": 15,
        "seconds": (6, 10),
        "default_seconds": 6,
        "aspects": ("16:9", "9:16"),
        "input_image": True,
        "input_video": False,
        "note_ru": "720p, можно прикрепить картинку как первый кадр",
        "note_en": "720p, an image can be attached as the first frame",
    },
}
VIDEO_MODEL_IDS: tuple[str, ...] = tuple(VIDEO_MODELS)
VIDEO_MODEL_CHOICES: tuple[str, ...] = ("auto", *VIDEO_MODEL_IDS)

VIDEO_MODEL_LABELS: dict[str, dict[str, str]] = {
    "ru": {"auto": "🎲 Авто", **{mid: str(meta["label"]) for mid, meta in VIDEO_MODELS.items()}},
    "en": {"auto": "🎲 Auto", **{mid: str(meta["label"]) for mid, meta in VIDEO_MODELS.items()}},
}


def _video_hints(lang: str) -> dict[str, str]:
    ru = lang == "ru"
    hints: dict[str, str] = {
        "auto": (
            "1 бесплатное видео в неделю на HappyWan, остальное платно"
            if ru else
            "1 free HappyWan video per week, others are paid"
        ),
    }
    for mid, meta in VIDEO_MODELS.items():
        price = float(meta["rub_per_sec"])
        note = meta["note_ru"] if ru else meta["note_en"]
        per = f"{price:g} ₽/сек"
        if mid == VIDEO_FREE_MODEL:
            hints[mid] = (
                f"1 бесплатное в неделю, потом {per}; {note}"
                if ru else
                f"1 free per week, then {per}; {note}"
            )
        else:
            hints[mid] = f"{per}; {note}" if ru else f"{per}; {note}"
    return hints


VIDEO_MODEL_HINTS: dict[str, dict[str, str]] = {
    "ru": _video_hints("ru"),
    "en": _video_hints("en"),
}

_video_usage: dict[str, dict[str, Any]] = {}
_video_locks: dict[str, asyncio.Lock] = {}


def normalize_video_choice(choice: str | None) -> str:
    value = str(choice or "auto").strip().lower()
    if value not in VIDEO_MODEL_CHOICES:
        return "auto"
    return value


def video_model_label(choice: str | None, lang: str = "ru") -> str:
    labels = VIDEO_MODEL_LABELS.get(lang, VIDEO_MODEL_LABELS["ru"])
    return labels.get(normalize_video_choice(choice), labels["auto"])


def video_model_info(model: str) -> dict[str, Any]:
    return VIDEO_MODELS.get(model, VIDEO_MODELS[VIDEO_FREE_MODEL])


def video_duration_options(choice: str | None) -> tuple[int, ...]:
    value = normalize_video_choice(choice)
    if value == "auto":
        return (5, 10)
    return tuple(video_model_info(value).get("seconds") or (5, 10))


def video_aspect_options(choice: str | None = None) -> tuple[str, ...]:
    return ("16:9", "9:16")


def video_seconds_for(model: str, requested: Any, fallback: int = 5) -> int:
    """Приводит длительность к допустимой для модели."""
    meta = video_model_info(model)
    lo = int(meta.get("min_seconds") or 5)
    hi = int(meta.get("max_seconds") or 10)
    try:
        value = int(requested) if requested not in (None, "") else 0
    except (TypeError, ValueError):
        value = 0
    if value <= 0:
        try:
            value = int(fallback)
        except (TypeError, ValueError):
            value = int(meta.get("default_seconds") or lo)
    if value < lo:
        # Если попросили меньше минимума — берём ближайшую допустимую
        # «круглую» длительность (например, 5 → 6 для grok).
        options = [int(x) for x in (meta.get("seconds") or (lo,))]
        value = min(options, key=lambda x: abs(x - value))
    if value > hi:
        value = hi
    return max(lo, min(hi, value))


def normalize_aspect_ratio(value: Any, model: str) -> str:
    meta = video_model_info(model)
    allowed = tuple(meta.get("aspects") or ("16:9", "9:16"))
    raw = str(value or "").strip().lower().replace("x", ":").replace(" ", "")
    if raw in ("портрет", "portrait", "вертикаль", "vertical"):
        raw = "9:16"
    elif raw in ("ландшафт", "landscape", "горизонталь", "horizontal", "wide"):
        raw = "16:9"
    if raw in allowed:
        return raw
    return str(allowed[0])


# ------------------------------------------------------------
# Учёт бесплатных видео (1 в неделю на happywan)
# ------------------------------------------------------------
def _load_usage() -> None:
    global _video_usage
    if not os.path.exists(VIDEO_USAGE_FILE):
        return
    try:
        with open(VIDEO_USAGE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            _video_usage = {str(k): v for k, v in data.items() if isinstance(v, dict)}
    except Exception as e:
        logger.warning(f"video_usage load: {e}")


def _save_usage() -> None:
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(VIDEO_USAGE_FILE, "w", encoding="utf-8") as f:
            json.dump(_video_usage, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.warning(f"video_usage save: {e}")


def _week_key() -> str:
    return msk_now().strftime("%G-W%V")


def _usage_key(platform: str, user_id: int) -> str:
    return f"{platform}_{user_id}"


def video_free_used(platform: str, user_id: int) -> int:
    if not user_id:
        return 0
    entry = _video_usage.get(_usage_key(platform, user_id))
    if not entry or entry.get("week") != _week_key():
        return 0
    try:
        return max(0, int(entry.get("used", 0)))
    except (TypeError, ValueError):
        return 0


def video_free_remaining(platform: str, user_id: int) -> int:
    return max(0, VIDEO_FREE_WEEKLY_LIMIT - video_free_used(platform, user_id))


def consume_free_video(platform: str, user_id: int) -> bool:
    """Списать бесплатное видео недели. Вызывать только после успеха."""
    if not user_id:
        return True
    if video_free_remaining(platform, user_id) <= 0:
        return False
    key = _usage_key(platform, user_id)
    _video_usage[key] = {"week": _week_key(), "used": video_free_used(platform, user_id) + 1}
    _save_usage()
    return True


# ------------------------------------------------------------
# Выбор модели, цены
# ------------------------------------------------------------
def video_cost(platform: str, user_id: int, model: str, seconds: int) -> float:
    meta = video_model_info(model)
    if model == VIDEO_FREE_MODEL and video_free_remaining(platform, user_id) > 0:
        return 0.0
    return round(float(meta.get("rub_per_sec") or 0.0) * max(1, int(seconds)), 2)


def choose_video_model(platform: str, user_id: int, choice: str | None, *,
                       has_image: bool = False, has_video: bool = False,
                       requested_seconds: int = 5) -> str:
    """Какая модель реально выполнит запрос.

    «Авто»: сначала бесплатный happywan (если не просят приложить картинку),
    для картинки — grok-imagine-video-1.5, если на балансе хватает; иначе
    самый дешёвый подходящий вариант.
    """
    from src.billing import get_balance
    value = normalize_video_choice(choice)
    if value != "auto":
        return value
    candidates: list[str] = []
    if has_image or has_video:
        candidates.append("grok-imagine-video-1.5")
    if video_free_remaining(platform, user_id) > 0:
        candidates.append(VIDEO_FREE_MODEL)
    candidates.extend(["happywan", "muse-video-2.0", "grok-imagine-video-1.5"])
    balance = get_balance(platform, user_id)
    seen: set[str] = set()
    for model in candidates:
        if model in seen:
            continue
        seen.add(model)
        meta = video_model_info(model)
        if has_image and not meta.get("input_image"):
            continue
        if has_video and not meta.get("input_video"):
            continue
        secs = video_seconds_for(model, requested_seconds)
        cost = video_cost(platform, user_id, model, secs)
        if cost <= 0 or balance + 1e-9 >= cost:
            return model
    # Если нужна картинка-кадр, а денег не хватает — пусть пользователь увидит
    # «не хватает баланса», а не получит молча текстовое видео без картинки.
    if has_image:
        return "grok-imagine-video-1.5"
    return VIDEO_FREE_MODEL


def video_can_generate(platform: str, user_id: int, choice: str | None, *,
                       seconds: int = 5, has_image: bool = False, has_video: bool = False) -> bool:
    from src.billing import get_balance
    model = choose_video_model(platform, user_id, choice, has_image=has_image, has_video=has_video,
                               requested_seconds=seconds)
    secs = video_seconds_for(model, seconds)
    cost = video_cost(platform, user_id, model, secs)
    if cost <= 0:
        return True
    return get_balance(platform, user_id) + 1e-9 >= cost


# ------------------------------------------------------------
# Разбор маркера !video
# ------------------------------------------------------------
_VIDEO_RE = re.compile(r"!video\b", re.IGNORECASE)


def extract_video_parts(text: str) -> tuple[dict[str, Any] | None, str, str]:
    """Возвращает (spec, before_text, after_text) для блока !video."""
    if not text:
        return None, "", ""
    m = _VIDEO_RE.search(text)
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
        # Модель иногда пишет «!video мопс говорит...» простым текстом вместо
        # JSON — это не повод кидать промпт пользователю: берём его как prompt.
        prompt_plain, after_plain = split_plain_marker_prompt(rest)
        if len(prompt_plain) >= 3:
            return {"prompt": prompt_plain[:2500]}, before, after_plain
        return None, "", ""
    try:
        spec = json.loads(spec_text)
    except Exception:
        return None, "", ""
    if not isinstance(spec, dict):
        return None, "", ""
    after = rest[consumed:].strip()
    return spec, before, after


# ------------------------------------------------------------
# HTTP: relay.fast /v1/videos
# ------------------------------------------------------------
def _parse_json_response(status: int, body: str) -> dict[str, Any]:
    text = (body or "").lstrip("\r\n\t ")
    try:
        payload = json.loads(text)
    except Exception:
        logger.warning(f"video provider bad json status={status}: {text[:300]}")
        raise RuntimeError("video provider returned invalid response")
    if isinstance(payload, dict) and payload.get("error"):
        err = payload.get("error")
        code = err.get("code") if isinstance(err, dict) else ""
        logger.warning(f"video provider error status={status}: {str(err)[:400]}")
        raise RuntimeError(f"video provider error {code}".strip())
    if status != 200:
        logger.warning(f"video provider status={status}: {text[:400]}")
        raise RuntimeError("video provider rejected the request")
    return payload if isinstance(payload, dict) else {}


async def create_video_job(model: str, prompt: str, seconds: int, aspect_ratio: str,
                          input_image: bytes | None = None) -> str:
    """Создаёт задачу генерации видео, возвращает её id."""
    if not RELAY_FAST_API_KEY:
        raise RuntimeError("video provider key is missing")
    headers = {"Authorization": f"Bearer {RELAY_FAST_API_KEY}"}
    timeout = aiohttp.ClientTimeout(total=120, sock_connect=20, sock_read=120)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        if input_image:
            form = aiohttp.FormData()
            form.add_field("model", model)
            form.add_field("prompt", prompt)
            form.add_field("seconds", str(seconds))
            form.add_field("aspect_ratio", aspect_ratio)
            form.add_field("input_reference", input_image,
                           filename="reference.png", content_type="image/png")
            async with session.post(f"{RELAY_API_BASE}/videos", data=form, headers=headers) as r:
                body = await r.text()
                payload = _parse_json_response(r.status, body)
        else:
            req = {
                "model": model,
                "prompt": prompt,
                "seconds": seconds,
                "aspect_ratio": aspect_ratio,
            }
            async with session.post(f"{RELAY_API_BASE}/videos", json=req, headers=headers) as r:
                body = await r.text()
                payload = _parse_json_response(r.status, body)
    job_id = str(payload.get("id") or payload.get("task_id") or "")
    if not job_id:
        raise RuntimeError("video provider returned no job id")
    return job_id


async def get_video_job(job_id: str) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {RELAY_FAST_API_KEY}"}
    timeout = aiohttp.ClientTimeout(total=60, sock_connect=20, sock_read=60)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(f"{RELAY_API_BASE}/videos/{job_id}", headers=headers) as r:
            body = await r.text()
            return _parse_json_response(r.status, body)


async def download_video(job_id: str, payload: dict[str, Any] | None = None) -> bytes | None:
    headers = {"Authorization": f"Bearer {RELAY_FAST_API_KEY}"}
    urls: list[str] = [f"{RELAY_API_BASE}/videos/{job_id}/content"]
    meta = (payload or {}).get("metadata")
    if isinstance(meta, dict) and meta.get("url"):
        urls.append(str(meta["url"]))
    timeout = aiohttp.ClientTimeout(total=300, sock_connect=20, sock_read=300)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        for url in urls:
            try:
                async with session.get(url, headers=headers) as r:
                    if r.status == 200:
                        data = await r.read()
                        if data:
                            return data
                    logger.debug(f"video download {url}: HTTP {r.status}")
            except Exception as e:
                logger.debug(f"video download {url}: {e}")
    return None


async def wait_video_job(job_id: str,
                         progress_cb: Callable[[int], Awaitable[None]] | None = None,
                         timeout_seconds: float = 1500.0,
                         poll_interval: float = 5.0) -> bytes | None:
    """Опрашивает задачу до готовности и скачивает mp4."""
    loop = asyncio.get_running_loop()
    started = loop.time()
    last_pct = -1
    payload: dict[str, Any] = {}
    while True:
        elapsed = loop.time() - started
        try:
            payload = await get_video_job(job_id)
        except Exception as e:
            # Одиночный сбой сети/5xx не должен убивать ожидание.
            logger.debug(f"video poll {job_id}: {e}")
            if elapsed > timeout_seconds:
                raise RuntimeError("video generation timed out")
            await asyncio.sleep(poll_interval)
            continue
        status = str(payload.get("status") or "").lower()
        if status in ("completed", "succeeded", "success"):
            break
        if status in ("failed", "error", "cancelled", "canceled"):
            err = payload.get("error")
            raise RuntimeError(f"video generation failed: {str(err or status)[:300]}")
        raw_pct = payload.get("progress")
        try:
            api_pct = int(raw_pct)
        except (TypeError, ValueError):
            api_pct = 0
        # Провайдер часто держит progress на 30 — подкручиваем время от времени,
        # чтобы пользователь видел движение, но не больше 95%.
        pct = max(2, min(95, max(api_pct, int(5 + elapsed / 3))))
        if progress_cb and pct != last_pct:
            last_pct = pct
            try:
                await progress_cb(pct)
            except Exception:
                pass
        if elapsed > timeout_seconds:
            raise RuntimeError("video generation timed out")
        await asyncio.sleep(poll_interval)
    if progress_cb:
        try:
            await progress_cb(100)
        except Exception:
            pass
    return await download_video(job_id, payload)


async def generate_video(model: str, prompt: str, seconds: int, aspect_ratio: str,
                         input_image: bytes | None = None,
                         progress_cb: Callable[[int], Awaitable[None]] | None = None) -> bytes | None:
    """Полный цикл: создать задачу → ждать → скачать видео."""
    meta = video_model_info(model)
    if input_image and not meta.get("input_image"):
        input_image = None
    job_id = await create_video_job(model, prompt, seconds, aspect_ratio, input_image)
    logger.info(f"🎬 video job {job_id} model={model} {seconds}s {aspect_ratio}")
    return await wait_video_job(job_id, progress_cb=progress_cb)


async def generate_for_user(platform: str, user_id: int, choice: str, spec: dict[str, Any],
                            refs: list[bytes] | None = None,
                            defaults: dict[str, Any] | None = None,
                            progress_cb: Callable[[int], Awaitable[None]] | None = None,
                            fallback_prompt: str | None = None) -> bytes | None:
    """Генерирует видео для пользователя со списанием/возвратом баланса."""
    from src.billing import add_credit, charge_balance
    defaults = defaults or {}
    prompt = str(spec.get("prompt") or spec.get("description") or "").strip()
    if not prompt:
        raise RuntimeError("empty video prompt")
    from src.util import is_generic_media_prompt
    fb = (fallback_prompt or "").strip()
    if is_generic_media_prompt(prompt) and fb and not is_generic_media_prompt(fb):
        # Модель написала заглушку «крутой видос по твоему промпту» — берём
        # конкретную просьбу пользователя (с мопсом, сюжетом и т.д.).
        prompt = fb
    prompt = prompt[:2500]
    has_image = bool(refs)
    raw_seconds = spec.get("seconds")
    if raw_seconds in (None, ""):
        raw_seconds = defaults.get("video_seconds") or defaults.get("seconds") or 5
    raw_aspect = spec.get("aspect_ratio") or spec.get("ratio") or defaults.get("video_aspect") or "16:9"
    model_choice = str(spec.get("model") or "").strip().lower()
    model_choice = {
        "muse": "muse-video-2.0", "muse-video": "muse-video-2.0",
        "grok": "grok-imagine-video-1.5", "grok-video": "grok-imagine-video-1.5",
        "wan": "happywan", "happy-wan": "happywan",
    }.get(model_choice, model_choice)
    if model_choice and model_choice not in VIDEO_MODEL_CHOICES:
        model_choice = ""
    effective_choice = choose_video_model(
        platform, user_id, model_choice or choice,
        has_image=has_image, requested_seconds=int(raw_seconds) if str(raw_seconds).isdigit() else 5,
    )
    seconds = video_seconds_for(effective_choice, raw_seconds,
                                fallback=int(defaults.get("video_seconds") or 5))
    aspect = normalize_aspect_ratio(raw_aspect, effective_choice)
    meta = video_model_info(effective_choice)
    input_image = refs[0] if (refs and meta.get("input_image")) else None
    cost = video_cost(platform, user_id, effective_choice, seconds)
    async with _video_locks.setdefault(_usage_key(platform, user_id), asyncio.Lock()):
        if cost and not charge_balance(platform, user_id, cost,
                                       note=f"video:{effective_choice}:{seconds}s"):
            raise RuntimeError("insufficient video balance")
        success = False
        try:
            result = await generate_video(effective_choice, prompt, seconds, aspect,
                                          input_image=input_image, progress_cb=progress_cb)
            success = bool(result)
            if success and cost <= 0 and effective_choice == VIDEO_FREE_MODEL:
                consume_free_video(platform, user_id)
            return result
        finally:
            if cost and not success:
                add_credit(platform, user_id, cost,
                           note=f"video refund:{effective_choice}:{seconds}s")


_load_usage()
