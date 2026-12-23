# Kulsh GPT | v2.47.0
# by (main author): starf6ll
# coauthor & bot hosting: pomidorka1515

"""Telegram inline keyboards and menu/start text."""

import html
from typing import Any, cast

from telebot.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

from src.image_gen import IMAGE_MODEL_CHOICES, IMAGE_MODEL_HINTS, image_model_label
from src.video_gen import (
    VIDEO_MODEL_CHOICES,
    VIDEO_MODEL_HINTS,
    video_aspect_options,
    video_duration_options,
    video_model_label,
)
from src.util import (
    DONATE_URL,
    GITHUB_URL,
    MINI_APP_URL,
    MODEL_GROUPS,
    MODEL_LIST,
    DRAW_EFFORTS,
    JsonDict,
    draw_effort_label,
    json_dict,
    tr,
    get_user_config,
    is_paid_model,
    model_display_name,
    model_group_label,
)


class StyledButton(InlineKeyboardButton):
    def __init__(self, text: str, style: str | None = None, **kwargs: Any) -> None:
        super().__init__(text, **kwargs)  # pyright: ignore[reportUnknownMemberType]
        self.style = style

    def to_dict(self) -> JsonDict:
        d = json_dict(cast(Any, super()).to_dict())
        if self.style:
            d['style'] = self.style
        return d


def btn(text: str, style: str | None = None, **kwargs: Any) -> StyledButton:
    return StyledButton(text, style=style, **kwargs)


def _cfg_cb(user_id: int, action: str, *args: str) -> str:
    """callback_data для кнопок настроек.

    Owner вшиваем прямо в callback_data, чтобы проверка «это не твои настройки»
    работала даже после рестарта бота и не зависела от памяти процесса.
    Формат: cfg:<owner_id>:<action>[:<arg1>][:<arg2>]
    """
    parts = ["cfg", str(user_id), action, *args]
    return ":".join(parts)


def mini_app_button(lang: str, is_private: bool) -> StyledButton:
    text = tr(lang, "btn_open_mini")
    if is_private:
        return btn(text, style="primary", web_app=WebAppInfo(url=MINI_APP_URL))
    return btn(text, style="primary", url=MINI_APP_URL)


def _mode_display(cfg: JsonDict, lang: str) -> str:
    # Режимы убраны: характер и навыки всегда одни и те же.
    return tr(lang, "mode_kent")


def config_text(platform: str, chat_id: int, user_id: int) -> str:
    cfg = get_user_config(platform, chat_id, user_id)
    lang = cfg.get("language", "ru")
    prompt_safe = html.escape(cfg.get("custom_prompt") or tr(lang, "cfg_prompt_default"))
    if len(prompt_safe) > 240:
        prompt_safe = prompt_safe[:240] + "…"
    line = "---"
    on = "✅"
    off = "❌"
    theme_disp = tr(lang, "dark") if cfg.get("theme", "dark") == "dark" else tr(lang, "light")
    stream_txt = on if cfg.get("streaming_enabled") else off
    search_txt = on if cfg.get("web_search_enabled", True) else off
    # В личке автономных сообщений нет, поэтому и настройки для них нет.
    is_private = platform == "tg" and int(chat_id) > 0
    random_line = "" if is_private else (
        f"{tr(lang, 'cfg_random')}: {on if cfg.get('random_messages_enabled', True) else off}\n"
    )
    return (
        f"# {tr(lang, 'cfg_title')}\n\n{line}\n\n"
        f"**{tr(lang, 'cfg_section_main')}**\n\n"
        f"{tr(lang, 'cfg_lang')}: {tr(lang, 'russian') if lang == 'ru' else tr(lang, 'english')}\n"
        f"{tr(lang, 'cfg_theme')}: {theme_disp}\n"
        f"{tr(lang, 'cfg_model')}: {model_display_name(cfg.get('model'), lang)}\n\n"
        f"{line}\n\n"
        f"**{tr(lang, 'cfg_section_content')}**\n\n"
        f"{tr(lang, 'cfg_websearch')}: {search_txt}\n"
        f"{tr(lang, 'cfg_drawing')}: {on if cfg.get('drawing_enabled', True) else off}\n"
        f"{tr(lang, 'cfg_image_model')}: {image_model_label(cfg.get('image_model', 'auto'), lang)}\n"
        f"{tr(lang, 'cfg_video_model')}: {video_model_label(cfg.get('video_model', 'auto'), lang)} · "
        f"{cfg.get('video_seconds', 5)} {tr(lang, 'cfg_video_seconds_suffix')} · {cfg.get('video_aspect', '16:9')}\n"
        f"{tr(lang, 'cfg_effort')}: {draw_effort_label(cfg.get('draw_effort'), lang)}\n"
        f"{tr(lang, 'cfg_sep')}: {on if cfg.get('separate_enabled', True) else off}\n"
        f"{tr(lang, 'cfg_stream')}: {stream_txt}\n\n"
        f"{line}\n\n"
        f"**{tr(lang, 'cfg_section_chat')}**\n\n"
        f"{tr(lang, 'cfg_stickers')}: {on if cfg.get('stickers_enabled', True) else off}\n"
        f"{tr(lang, 'cfg_autoreply')}: {on if cfg.get('random_reply_enabled') else off}\n"
        f"{random_line}\n"
        f"{line}\n\n"
        f"**{tr(lang, 'cfg_section_other')}**\n\n"
        f"{tr(lang, 'cfg_edit_prompt')}: {prompt_safe}"
    )


def build_main_config_keyboard(platform: str, chat_id: int, user_id: int,
                               show_group_settings: bool = False,
                               group_cross: bool = False) -> InlineKeyboardMarkup:
    cfg = get_user_config(platform, chat_id, user_id)
    lang = cfg.get("language", "ru")
    random_cfg = get_user_config(platform, chat_id, 0) if show_group_settings else cfg
    cb = lambda action, *args: _cfg_cb(user_id, action, *args)  # noqa: E731
    kb = InlineKeyboardMarkup()
    kb.row(  # pyright: ignore[reportUnknownMemberType]
        btn(tr(lang, "cfg_lang"), style=None, callback_data=cb("lang")),
        btn(tr(lang, "cfg_theme"), style=None, callback_data=cb("theme")),
    )
    kb.row(  # pyright: ignore[reportUnknownMemberType]
        btn(f"{tr(lang, 'cfg_model')}: {model_display_name(cfg.get('model'), lang)}",
            style=None, callback_data=cb("model")),
        btn(f"{tr(lang, 'cfg_effort')}: {draw_effort_label(cfg.get('draw_effort'), lang)}",
            style=None, callback_data=cb("effort")),
    )
    kb.row(  # pyright: ignore[reportUnknownMemberType]
        btn(f"{tr(lang, 'cfg_websearch')}: {'✅' if cfg.get('web_search_enabled', True) else '❌'}",
            style=None, callback_data=cb("websearch")),
        btn(f"{tr(lang, 'cfg_drawing')}: {'✅' if cfg.get('drawing_enabled', True) else '❌'}",
            style=None, callback_data=cb("drawing")),
    )
    kb.row(btn(tr(lang, "cfg_image_model") + f": {image_model_label(cfg.get('image_model', 'auto'), lang)}",
               style=None, callback_data=cb("image_model")))
    kb.row(btn(tr(lang, "cfg_video_model") + f": {video_model_label(cfg.get('video_model', 'auto'), lang)}",
               style=None, callback_data=cb("video")))
    kb.row(  # pyright: ignore[reportUnknownMemberType]
        btn(f"{tr(lang, 'cfg_sep')}: {'✅' if cfg.get('separate_enabled', True) else '❌'}",
            style=None, callback_data=cb("separate")),
        btn(f"{tr(lang, 'cfg_stream')}: {'✅' if cfg.get('streaming_enabled') else '❌'}",
            style=None, callback_data=cb("streaming")),
    )
    kb.row(  # pyright: ignore[reportUnknownMemberType]
        btn(f"{tr(lang, 'cfg_stickers')}: {'✅' if cfg.get('stickers_enabled', True) else '❌'}",
            style=None, callback_data=cb("stickers")),
        btn(f"{tr(lang, 'cfg_autoreply')}: {'✅' if cfg.get('random_reply_enabled') else '❌'}",
            style=None, callback_data=cb("autoreply")),
    )
    if platform == "tg" and int(chat_id) > 0:
        # В личке автономных сообщений нет — кнопка не показывается.
        kb.row(btn(tr(lang, "cfg_edit_prompt"), style="primary", callback_data=cb("prompt")))
    else:
        kb.row(  # pyright: ignore[reportUnknownMemberType]
            btn(f"{tr(lang, 'cfg_random')}: {'✅' if random_cfg.get('random_messages_enabled', True) else '❌'}",
                style=None, callback_data=cb("random")),
            btn(tr(lang, "cfg_edit_prompt"), style="primary", callback_data=cb("prompt")),
        )
    if show_group_settings:
        kb.row(  # pyright: ignore[reportUnknownMemberType]
            btn(f"🌐 Межчатовые сообщения: {'✅' if group_cross else '❌'}",
                style=None, callback_data=cb("group_cross")),
        )
    kb.row(  # pyright: ignore[reportUnknownMemberType]
        btn(tr(lang, "cfg_reset_memory"), style="danger", callback_data=cb("reset_memory")),
        btn(tr(lang, "cfg_reset_prompt"), style="danger", callback_data=cb("reset_prompt")),
    )
    kb.row(  # pyright: ignore[reportUnknownMemberType]
        btn(tr(lang, "cfg_apply_close"), style="success", callback_data=cb("apply"))
    )
    return kb


def build_model_keyboard(platform: str, chat_id: int, user_id: int,
                         company_index: int | None = None) -> InlineKeyboardMarkup:
    cfg = get_user_config(platform, chat_id, user_id)
    lang = cfg.get("language", "ru")
    cur = cfg.get("model")
    cb = lambda action, *args: _cfg_cb(user_id, action, *args)  # noqa: E731
    kb = InlineKeyboardMarkup()

    if company_index is None:
        kb.row(btn(f"{'🔘' if not cur else '▫️'} {tr(lang, 'cfg_auto')}",
                   style="success" if not cur else None,
                   callback_data=cb("model_set", "auto")))  # pyright: ignore[reportUnknownMemberType]
        row: list[StyledButton] = []
        for i, (company, models) in enumerate(MODEL_GROUPS):
            mark = "🔘" if (cur and cur in models) else "▫️"
            row.append(btn(f"{mark} {model_group_label(company, lang)}", style=None,
                           callback_data=cb("model_co", str(i))))
            if len(row) == 2:
                kb.row(*row)  # pyright: ignore[reportUnknownMemberType]
                row = []
        if row:
            kb.row(*row)  # pyright: ignore[reportUnknownMemberType]
        kb.row(btn(tr(lang, "cfg_back"), style="primary", callback_data=cb("model_back")))  # pyright: ignore[reportUnknownMemberType]
        return kb

    company_index = max(0, min(company_index, len(MODEL_GROUPS) - 1))
    _company, models = MODEL_GROUPS[company_index]
    row = []
    for model in models:
        if model not in MODEL_LIST:
            continue
        idx = MODEL_LIST.index(model)
        mark = "🔘" if cur == model else "▫️"
        gem = " 💳" if is_paid_model(model) else ""
        row.append(btn(f"{mark} {model_display_name(model, lang)}{gem}", style=None,
                       callback_data=cb("model_set", str(idx))))
        if len(row) == 2:
            kb.row(*row)  # pyright: ignore[reportUnknownMemberType]
            row = []
    if row:
        kb.row(*row)  # pyright: ignore[reportUnknownMemberType]
    kb.row(  # pyright: ignore[reportUnknownMemberType]
        btn(tr(lang, "cfg_back"), style="primary", callback_data=cb("model")),
        btn(tr(lang, "cfg_auto"), style=None, callback_data=cb("model_set", "auto")),
    )
    return kb


def build_mode_keyboard(platform: str, chat_id: int, user_id: int, is_private: bool = True) -> InlineKeyboardMarkup:
    cfg = get_user_config(platform, chat_id, user_id)
    lang = cfg.get("language", "ru")
    cur = str(cfg.get("communication_mode", "kent"))
    cb = lambda action, *args: _cfg_cb(user_id, action, *args)  # noqa: E731
    kb = InlineKeyboardMarkup()

    def mark(mode: str) -> str:
        return "🔘" if cur == mode else "▫️"

    kb.row(btn(f"{mark('kent')} {tr(lang, 'mode_kent')}",  # pyright: ignore[reportUnknownMemberType]
               style="primary" if cur == "kent" else None,
               callback_data=cb("mode_set", "kent")))
    kb.row(btn(f"{mark('assistant')} {tr(lang, 'mode_assistant')}",  # pyright: ignore[reportUnknownMemberType]
               style="primary" if cur == "assistant" else None,
               callback_data=cb("mode_set", "assistant")))
    if is_private:
        kb.row(btn(f"{mark('pro')} {tr(lang, 'mode_pro')}",  # pyright: ignore[reportUnknownMemberType]
                   style="primary" if cur == "pro" else None,
                   callback_data=cb("mode_set", "pro")))
    kb.row(btn(tr(lang, "cfg_back_slash"), style="primary", callback_data=cb("sub_back")))  # pyright: ignore[reportUnknownMemberType]
    return kb


def build_lang_keyboard(platform: str, chat_id: int, user_id: int) -> InlineKeyboardMarkup:
    cfg = get_user_config(platform, chat_id, user_id)
    cur = cfg.get("language", "ru")
    lang = cfg.get("language", "ru")
    cb = lambda action, *args: _cfg_cb(user_id, action, *args)  # noqa: E731
    kb = InlineKeyboardMarkup()
    kb.row(  # pyright: ignore[reportUnknownMemberType]
        btn(f"{'🔘' if cur == 'ru' else '▫️'} Русский 🇷🇺",
            style="primary" if cur == "ru" else None, callback_data=cb("lang_set", "ru")),
        btn(f"{'🔘' if cur == 'en' else '▫️'} English 🇬🇧",
            style="primary" if cur == "en" else None, callback_data=cb("lang_set", "en")),
    )
    kb.row(btn(tr(lang, "cfg_back_slash"), style="primary", callback_data=cb("sub_back")))  # pyright: ignore[reportUnknownMemberType]
    return kb


def build_theme_keyboard(platform: str, chat_id: int, user_id: int) -> InlineKeyboardMarkup:
    cfg = get_user_config(platform, chat_id, user_id)
    cur = cfg.get("theme", "dark")
    lang = cfg.get("language", "ru")
    cb = lambda action, *args: _cfg_cb(user_id, action, *args)  # noqa: E731
    kb = InlineKeyboardMarkup()
    kb.row(  # pyright: ignore[reportUnknownMemberType]
        btn(f"{'🔘' if cur == 'dark' else '▫️'} {'Тёмная 🌑' if lang == 'ru' else 'Dark 🌑'}",
            style="primary" if cur == "dark" else None, callback_data=cb("theme_set", "dark")),
        btn(f"{'🔘' if cur == 'light' else '▫️'} {'Светлая ☀️' if lang == 'ru' else 'Light ☀️'}",
            style="primary" if cur == "light" else None, callback_data=cb("theme_set", "light")),
    )
    kb.row(btn(tr(lang, "cfg_back_slash"), style="primary", callback_data=cb("sub_back")))  # pyright: ignore[reportUnknownMemberType]
    return kb


def build_effort_keyboard(platform: str, chat_id: int, user_id: int) -> InlineKeyboardMarkup:
    cfg = get_user_config(platform, chat_id, user_id)
    lang = cfg.get("language", "ru")
    cur = str(cfg.get("draw_effort") or "medium")
    cb = lambda action, *args: _cfg_cb(user_id, action, *args)  # noqa: E731
    kb = InlineKeyboardMarkup()
    for effort in DRAW_EFFORTS:
        mark = "🔘" if cur == effort else "▫️"
        kb.row(btn(f"{mark} {draw_effort_label(effort, lang)}", style=None,
                   callback_data=cb("effort_set", effort)))  # pyright: ignore[reportUnknownMemberType]
    kb.row(btn(tr(lang, "cfg_back_slash"), style="primary", callback_data=cb("sub_back")))  # pyright: ignore[reportUnknownMemberType]
    return kb


def effort_text(platform: str, chat_id: int, user_id: int) -> str:
    cfg = get_user_config(platform, chat_id, user_id)
    lang = cfg.get("language", "ru")
    current = str(cfg.get("draw_effort") or "medium")
    hints = {
        "ru": {
            "low": "быстро и просто, минимум деталей",
            "medium": "обычный баланс скорости и качества",
            "high": "подробнее, больше деталей и проработки",
            "xhigh": "высокая детализация",
            "max": "максимальная детализация",
        },
        "en": {
            "low": "fast and simple, minimal detail",
            "medium": "balanced speed and quality",
            "high": "more detail and polish",
            "xhigh": "high detail",
            "max": "maximum detail",
        },
    }.get(lang, {})
    lines = [f"# {tr(lang, 'cfg_effort')}", "", "---", ""]
    lines.append(
        "Насколько детально рисовать картинки: и через генератор, и вручную. "
        "На обычные ответы ИИ это не влияет."
        if lang == "ru" else
        "How detailed drawings are: both generated and hand-drawn. "
        "It does not affect regular AI replies."
    )
    lines.append("")
    lines.append(f"**{tr(lang, 'cfg_current')}:** {draw_effort_label(current, lang)}")
    lines.append("")
    for effort in DRAW_EFFORTS:
        lines.append(f"• **{draw_effort_label(effort, lang)}** — {hints.get(effort, '')}")
    return "\n".join(lines)


def image_model_text(platform: str, chat_id: int, user_id: int) -> str:
    cfg = get_user_config(platform, chat_id, user_id)
    lang = cfg.get("language", "ru")
    current = cfg.get("image_model", "auto")
    lines = [f"# {tr(lang, 'cfg_image_model')}", "", "---", ""]
    lines.append(f"**{tr(lang, 'cfg_current')}:** {image_model_label(current, lang)}")
    lines.append("")
    hints = IMAGE_MODEL_HINTS.get(lang, IMAGE_MODEL_HINTS["ru"])
    for choice in IMAGE_MODEL_CHOICES:
        lines.append(f"• **{image_model_label(choice, lang)}** — {hints[choice]}")
    return "\n".join(lines)


def build_image_model_keyboard(platform: str, chat_id: int, user_id: int) -> InlineKeyboardMarkup:
    cfg = get_user_config(platform, chat_id, user_id)
    lang = cfg.get("language", "ru")
    current = cfg.get("image_model", "auto")
    cb = lambda action, *args: _cfg_cb(user_id, action, *args)  # noqa: E731
    kb = InlineKeyboardMarkup()
    for choice in IMAGE_MODEL_CHOICES:
        mark = "🔘" if current == choice else "▫️"
        kb.row(btn(f"{mark} {image_model_label(choice, lang)}", style=None,
                   callback_data=cb("image_set", choice)))  # pyright: ignore[reportUnknownMemberType]
    kb.row(btn(tr(lang, "cfg_back_slash"), style="primary", callback_data=cb("sub_back")))  # pyright: ignore[reportUnknownMemberType]
    return kb


def video_text(platform: str, chat_id: int, user_id: int) -> str:
    cfg = get_user_config(platform, chat_id, user_id)
    lang = cfg.get("language", "ru")
    current = str(cfg.get("video_model") or "auto")
    seconds = cfg.get("video_seconds", 5)
    aspect = cfg.get("video_aspect", "16:9")
    hints = VIDEO_MODEL_HINTS.get(lang, VIDEO_MODEL_HINTS["ru"])
    lines = [f"# {tr(lang, 'cfg_video_model')}", "", "---", ""]
    lines.append(
        f"**{tr(lang, 'cfg_current')}:** {video_model_label(current, lang)} · "
        f"{seconds} {tr(lang, 'cfg_video_seconds_suffix')} · {aspect}"
    )
    lines.append("")
    for choice in VIDEO_MODEL_CHOICES:
        lines.append(f"• **{video_model_label(choice, lang)}** — {hints.get(choice, '')}")
    lines.append("")
    lines.append(
        "Длительность и формат можно поменять здесь, а можно попросить в сообщении "
        "(\"10 секунд\", \"вертикальное\"). Картинку первым кадром умеет Grok."
        if lang == "ru" else
        "Duration and aspect can be changed here or in your message. "
        "Grok can take an image as the first frame."
    )
    return "\n".join(lines)


def build_video_keyboard(platform: str, chat_id: int, user_id: int) -> InlineKeyboardMarkup:
    cfg = get_user_config(platform, chat_id, user_id)
    lang = cfg.get("language", "ru")
    current = str(cfg.get("video_model") or "auto")
    seconds_cur = cfg.get("video_seconds", 5)
    aspect_cur = str(cfg.get("video_aspect") or "16:9")
    cb = lambda action, *args: _cfg_cb(user_id, action, *args)  # noqa: E731
    kb = InlineKeyboardMarkup()
    for choice in VIDEO_MODEL_CHOICES:
        mark = "🔘" if current == choice else "▫️"
        kb.row(btn(f"{mark} {video_model_label(choice, lang)}", style=None,
                   callback_data=cb("video_model_set", choice)))
    row = []
    for sec in video_duration_options(current):
        mark = "🔘" if int(seconds_cur) == sec else "▫️"
        row.append(btn(f"{mark} {sec} {tr(lang, 'cfg_video_seconds_suffix')}", style=None,
                       callback_data=cb("video_seconds_set", str(sec))))
    if row:
        kb.row(*row)
    row = []
    for ratio in video_aspect_options(current):
        mark = "🔘" if aspect_cur == ratio else "▫️"
        row.append(btn(f"{mark} {ratio}", style=None,
                       callback_data=cb("video_aspect_set", ratio.replace(":", "x"))))
    if row:
        kb.row(*row)
    kb.row(btn(tr(lang, "cfg_back_slash"), style="primary", callback_data=cb("sub_back")))
    return kb


def model_picker_text(platform: str, chat_id: int, user_id: int,
                      company_index: int | None = None) -> str:
    cfg = get_user_config(platform, chat_id, user_id)
    lang = cfg.get("language", "ru")
    lines = [
        f"# {tr(lang, 'cfg_choose_model')}",
        "",
        "---",
        "",
        f"**{tr(lang, 'cfg_current')}:** {model_display_name(cfg.get('model'), lang)}",
        "",
    ]
    if company_index is None:
        lines.append(f"**{tr(lang, 'cfg_auto')}** — {tr(lang, 'cfg_auto_hint')}")
        lines.append("")
        lines.append(tr(lang, "cfg_pick_company"))
    else:
        company_index = max(0, min(company_index, len(MODEL_GROUPS) - 1))
        company, _models = MODEL_GROUPS[company_index]
        lines.append(f"**{model_group_label(company, lang)}**")
        lines.append("")
        lines.append(tr(lang, "cfg_pick_model"))
    return "\n".join(lines).rstrip()


def mode_picker_text(platform: str, chat_id: int, user_id: int, is_private: bool = True) -> str:
    cfg = get_user_config(platform, chat_id, user_id)
    lang = cfg.get("language", "ru")
    lines = [
        f"# {tr(lang, 'cfg_choose_mode')}",
        "",
        "---",
        "",
        f"- **{tr(lang, 'mode_kent')}** — {tr(lang, 'mode_kent_hint')}",
        f"- **{tr(lang, 'mode_assistant')}** — {tr(lang, 'mode_assistant_hint')}",
    ]
    if is_private:
        lines.append(f"- **{tr(lang, 'mode_pro')}** — {tr(lang, 'mode_pro_hint')}")
    return "\n".join(lines)


# ============================================================
# МЕНЮ / START
# ============================================================
def build_menu_text(lang: str) -> str:
    return (
        "|K|*U*|L|*S*|H|\n\n"
        f"# {tr(lang, 'menu_title')}\n\n"
        f"---\n\n"
        f"{tr(lang, 'menu_intro')}\n\n"
        f"**{tr(lang, 'menu_available')}**\n\n"
        f"- {tr(lang, 'menu_mini_app')}\n"
        f"- {tr(lang, 'menu_settings_item')}\n"
        f"- {tr(lang, 'menu_commands')}\n"
        f"- {tr(lang, 'menu_balance_item')}\n"
        f"- {tr(lang, 'menu_donate_item')}\n"
        f"- {tr(lang, 'menu_github_item')}"
    )


def build_start_text(lang: str) -> str:
    return (
        f"# {tr(lang, 'start_title')}\n\n"
        f"---\n\n"
        f"{tr(lang, 'start_intro')}\n\n"
        f"**{tr(lang, 'start_where')}**\n\n"
        f"- {tr(lang, 'start_mini_app')}\n"
        f"- {tr(lang, 'start_menu')}\n"
        f"- {tr(lang, 'start_config')}\n\n"
        f"🍷🗿 {MINI_APP_URL}"
    )


def build_menu_keyboard(lang: str, is_private: bool = True) -> InlineKeyboardMarkup:
    kb = InlineKeyboardMarkup()
    kb.row(mini_app_button(lang, is_private))  # pyright: ignore[reportUnknownMemberType]
    kb.row(  # pyright: ignore[reportUnknownMemberType]
        btn(tr(lang, "btn_settings"), style="success", callback_data="menu:settings"),
        btn(tr(lang, "btn_commands"), style=None, callback_data="menu:help"),
    )
    kb.row(  # pyright: ignore[reportUnknownMemberType]
        btn(tr(lang, "btn_balance"), style=None, callback_data="menu:balance"),
        btn(tr(lang, "btn_donate"), style=None, url=DONATE_URL),
    )
    kb.row(btn(tr(lang, "btn_github"), style=None, url=GITHUB_URL))  # pyright: ignore[reportUnknownMemberType]
    kb.row(  # pyright: ignore[reportUnknownMemberType]
        btn(tr(lang, "btn_close"), style="danger", callback_data="menu:close")
    )
    return kb


def build_start_keyboard(lang: str, is_private: bool = True) -> InlineKeyboardMarkup:
    kb = InlineKeyboardMarkup()
    kb.row(mini_app_button(lang, is_private))  # pyright: ignore[reportUnknownMemberType]
    kb.row(  # pyright: ignore[reportUnknownMemberType]
        btn(tr(lang, "btn_menu"), style="success", callback_data="menu:open"),
        btn(tr(lang, "btn_settings"), style=None, callback_data="menu:settings"),
    )
    kb.row(  # pyright: ignore[reportUnknownMemberType]
        btn(tr(lang, "btn_balance"), style=None, callback_data="menu:balance"),
        btn(tr(lang, "btn_donate"), style=None, url=DONATE_URL),
    )
    kb.row(btn(tr(lang, "btn_github"), style=None, url=GITHUB_URL))  # pyright: ignore[reportUnknownMemberType]
    return kb
