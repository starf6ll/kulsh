import unittest
import tempfile
import json
import os
import time
from pathlib import Path
from collections import deque
from unittest.mock import AsyncMock, patch

from src import ai, util


class OutputTests(unittest.TestCase):
    def test_inline_timestamp_is_a_whole_separator(self):
        parts, _ = util.process_ai_response("первое [20:39 (только что)] второе")
        self.assertEqual(parts, ["первое", "второе"])

    def test_time_is_removed_without_splitting(self):
        parts, _ = util.process_ai_response("первое [20:39 (только что)] второе", False)
        self.assertEqual(parts, ["первое второе"])

    def test_code_and_ordinary_time_survive(self):
        self.assertIn("[20:39]", util.strip_time_prefixes("```\n[20:39]\n```"))
        self.assertEqual(util.strip_time_prefixes("встреча в 20:39"), "встреча в 20:39")

    def test_history_preserves_timestamps(self):
        messages = util.memory_to_messages(deque([{"type": "bot", "text": "привет", "time": "20:39"}]))
        self.assertEqual(messages[0]["text"], "[20:39] привет")

    def test_usage_tokens_ignore_cached_input(self):
        usage = {"prompt_tokens": 10000, "completion_tokens": 200,
                 "prompt_tokens_details": {"cached_tokens": 8000}}
        self.assertEqual(ai._usage_tokens(usage, "x"), 2200)

    def test_private_config_hides_random_setting(self):
        from src import ui
        random_label = util.tr("ru", "cfg_random")
        self.assertNotIn(random_label, ui.config_text("tg", 42, 42))
        self.assertIn(random_label, ui.config_text("tg", -100, 42))

    def test_system_role_is_not_embedded_in_user_content(self):
        messages = ai._to_openai_messages([{"role": "user", "parts": [{"text": "hi"}]}], "rules", True)
        self.assertEqual([m["role"] for m in messages], ["system", "user"])


class RoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_easy_uses_luna_first(self):
        with patch.object(ai, "_jev_complexity", AsyncMock(return_value="easy")):
            result = await ai._pick_auto_models(False, "привет", False, "tg", 1, "default")
        self.assertEqual(result[0], "gpt-6-luna")
        self.assertFalse(any(ai.is_paid_model(m) for m in result))

    async def test_sol_is_never_in_free_pool(self):
        with patch.object(ai, "_jev_complexity", AsyncMock(return_value="easy")):
            result = await ai._pick_auto_models(False, "привет", False, "tg", 1, "default")
        self.assertNotIn("gpt-6.1-sol", result)

    async def test_hard_vision_and_paid_constraints(self):
        with patch.object(ai, "_jev_complexity", AsyncMock(return_value="hard")):
            result = await ai._pick_auto_models(True, "сложная задача", False, "tg", 1, "default")
        self.assertNotIn("deepseek-v4-pro", result)
        self.assertFalse(any(ai.is_paid_model(m) for m in result))

    async def test_observer_prompt_is_user_message_and_skips_summary(self):
        key = "tg_-100"
        ai.long_term_memory[key] = {
            "facts": ["Фолз любит чай " + "x" * 200],
            "events": [{"date": "12.11", "text": "тест"}],
            "summary": "СТАРОЕ РЕЗЮМЕ",
        }
        captured = []

        async def fake_chat(provider, url, api_key, model_name, messages, temp, on_delta=None):
            captured.extend(messages)
            return "тихо тут", None

        try:
            with patch.object(ai, "_pick_auto_models", AsyncMock(return_value=["deepseek-v4.1-flash"])), \
                    patch.object(ai, "_ask_openai_chat", fake_chat):
                out = await ai.ask_ai_async(
                    prompt="Посмотри на историю чата.",
                    context_type="observer",
                    messages=[{"role": "user", "text": "привет"}],
                    chat_id=-100, user_id=0,
                )
            self.assertEqual(out, "тихо тут")
        finally:
            ai.long_term_memory.pop(key, None)
        system = captured[0]["content"]
        self.assertNotIn("СТАРОЕ РЕЗЮМЕ", system)  # автономный пост не тянет сводку
        self.assertTrue(system.rstrip().endswith("с текста."))
        self.assertEqual(captured[-1]["role"], "user")
        self.assertIn("Ты молча наблюдаешь за чатом", captured[-1]["content"])

    async def test_summary_incremental_and_no_repeat_call(self):
        key = "test_summary"
        ai.long_term_memory.pop(key, None)
        older = [{"role": "user", "text": "hello"}]
        try:
            with patch.object(ai, "_ask_openai_chat", AsyncMock(return_value=("summary", None))) as call, \
                    patch.object(ai, "save_long_term_memory"):
                self.assertEqual(await ai._compact_history(key, older), "summary")
                self.assertEqual(await ai._compact_history(key, older), "summary")
                self.assertEqual(call.await_count, 1)
        finally:
            ai.long_term_memory.pop(key, None)


class SecretTests(unittest.TestCase):
    def test_update_env_merges_only_keys_without_echo(self):
        from src import admin_panel
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(util, "BASE_DIR", directory), \
                patch.dict("os.environ", {}, clear=False):
            Path(directory, ".env").write_text("OTHER=keep\n", encoding="utf-8")
            admin_panel._update_env_secrets("EXAMPLE_API_KEY=abc123\nOTHER=overwrite\n")
            content = Path(directory, ".env").read_text(encoding="utf-8")
            self.assertIn("OTHER=keep", content)
            self.assertIn("EXAMPLE_API_KEY='abc123'", content)


class AgentTests(unittest.IsolatedAsyncioTestCase):
    def test_agent_markers_are_extracted(self):
        cleaned, markers, _ = util.extract_utility_markers(
            "ок !tell петя :: привет, это от пети\n!notify_owner странное сообщение\n!refuse спам"
        )
        self.assertIn("tell:петя\x1fпривет, это от пети", markers)
        self.assertIn("notify_owner:странное сообщение", markers)
        self.assertIn("refuse:спам", markers)
        self.assertEqual(cleaned, "ок")

    def test_tell_keeps_platform_prefix_target(self):
        cleaned, markers, _ = util.extract_utility_markers("!tell tg:-100123 :: привет")
        self.assertEqual(markers, ["tell:tg:-100123\x1fпривет"])
        self.assertEqual(cleaned, "")

    def test_tell_empty_payload_does_not_become_colon(self):
        cleaned, markers, _ = util.extract_utility_markers("!tell tg:-100 ::")
        self.assertEqual(markers, ["tell:tg:-100\x1f"])
        self.assertEqual(cleaned, "")

    def test_tell_absorbs_image_block_from_next_line(self):
        cleaned, markers, _ = util.extract_utility_markers(
            '!tell Кенты :: вот\n!image\n```json\n{"width":100}\n```\nготово'
        )
        self.assertEqual(cleaned, "готово")
        self.assertEqual(len(markers), 1)
        self.assertTrue(markers[0].startswith("tell:Кенты\x1fвот !image"))
        self.assertIn('"width":100', markers[0])

    def test_agent_actions_are_removed_before_image_processing(self):
        cleaned, actions = util.extract_agent_actions(
            'ща\n!tell Кенты :: !image\n```json\n{"prompt":"мопс"}\n```'
        )
        self.assertEqual(cleaned, "ща")
        self.assertEqual(len(actions), 1)
        self.assertTrue(actions[0].startswith("tell:Кенты\x1f!image"))
        self.assertIn('"prompt":"мопс"', actions[0])

    def test_duplicate_tells_are_not_deduped(self):
        markers = ["tell:Кенты\x1fпривет", "tell:Кенты\x1fпривет", "sticker", "sticker"]
        self.assertEqual(
            util.dedupe_markers(markers),
            ["tell:Кенты\x1fпривет", "tell:Кенты\x1fпривет", "sticker"],
        )

    def test_memory_fact_is_trimmed(self):
        long_fact = "Петя: " + "а" * 1000
        cleaned = ai._clean_memory_fact(long_fact)
        self.assertLessEqual(len(cleaned), ai.MEMORY_FACT_MAX_CHARS)
        self.assertTrue(cleaned.startswith("Петя:"))

    def test_reply_target(self):
        self.assertEqual(util.take_reply_target("!reply:123 привет"), ("привет", 123))
        self.assertEqual(util.take_reply_target("привет"), ("привет", None))

    def test_reply_markers_survive_response_processing(self):
        segments, _ = util.process_ai_response(
            "!reply:123 привет!separate!reply:456 пока", separate_enabled=True
        )
        self.assertEqual([util.take_reply_target(seg) for seg in segments],
                         [("привет", 123), ("пока", 456)])

    async def test_cross_chat_to_user_needs_no_source_permission(self):
        from src import agent
        old_groups, old_contacts, old_text = agent._groups, agent._contacts, agent._send_text
        try:
            agent._groups = {}
            agent._contacts = {"tg:1": {"platform": "tg", "id": 1, "display": "Петя",
                                        "username": "petya", "private": True}}
            agent._send_text = AsyncMock(return_value=True)
            result = await agent.tell("tg", 9, False, 2, "петя", "привет")
            self.assertTrue(result["ok"])
            self.assertEqual(result["name"], "Петя")
        finally:
            agent._groups, agent._contacts, agent._send_text = old_groups, old_contacts, old_text

    async def test_cross_chat_into_group_follows_target_setting(self):
        from src import agent, chats
        old_groups, old_text, old_chats = agent._groups, agent._send_text, chats._chats
        try:
            agent._groups = {}
            agent._send_text = AsyncMock(return_value=True)
            chats._chats = {"tg:-100": {"platform": "tg", "id": -100,
                                        "kind": "group", "title": "Кенты"}}
            result = await agent.tell("tg", 9, False, 2, "Кенты", "привет")
            self.assertFalse(result["ok"])
            self.assertEqual(result["reason"], "cross_chat_disabled")
            agent._groups = {"tg_-100": {"cross_chat_enabled": True}}
            result = await agent.tell("tg", 9, False, 2, "Кенты", "привет")
            self.assertTrue(result["ok"])
            self.assertEqual(result["target"], "chat")
        finally:
            agent._groups, agent._send_text, chats._chats = old_groups, old_text, old_chats

    async def test_owner_alias_resolves_without_contact_history(self):
        from src import agent
        old_contacts, old_text = agent._contacts, agent._send_text
        try:
            agent._contacts = {}
            agent._send_text = AsyncMock(return_value=True)
            result = await agent.tell("tg", 9, True, 2, "фолз", "привет")
            self.assertTrue(result["ok"])
        finally:
            agent._contacts, agent._send_text = old_contacts, old_text

    def test_image_model_labels_are_human_readable(self):
        from src.image_gen import image_model_label
        self.assertEqual(image_model_label("auto", "ru"), "🎲 Авто")
        self.assertEqual(image_model_label("auto", "en"), "🎲 Auto")
        self.assertEqual(image_model_label("flare", "ru"), "GPT Image 2.5 Flare")
        self.assertEqual(image_model_label("sunburst", "ru"), "GPT Image 2.5 Sunburst")
        self.assertEqual(image_model_label("paint", "ru"), "Kulsh (SVG)")

    def test_group_toggles_have_expected_defaults(self):
        from src import agent
        old_groups = agent._groups
        try:
            agent._groups = {}
            self.assertFalse(agent.cross_chat_allowed("tg", -100, False))
            self.assertTrue(agent.cross_chat_allowed("tg", 42, True))
            self.assertTrue(agent.autonomous_allowed("tg", -100))
        finally:
            agent._groups = old_groups

    async def test_autonomous_post_uses_observer_when_history_exists(self):
        from src import loops
        memory = deque([{"type": "bot", "ts": 1, "text": "я тут сам с собой"}])
        with patch.object(loops, "get_chat_memory", return_value=memory), \
                patch.object(loops, "memory_to_messages", return_value=[{"role": "model", "text": "..."}]), \
                patch.object(loops, "ask_ai_async", AsyncMock(return_value="раз!separateдва")) as ask, \
                patch.object(loops.agent, "deliver_message", AsyncMock(return_value=True)), \
                patch.object(loops, "add_bot_memory"):
            await loops._autonomous_post("tg", -100, 0)
        self.assertEqual(ask.await_args.kwargs["context_type"], "observer")
        self.assertIsNotNone(ask.await_args.kwargs["messages"])

    async def test_autonomous_post_uses_random_without_history(self):
        from src import loops
        memory = deque()
        with patch.object(loops, "get_chat_memory", return_value=memory), \
                patch.object(loops, "ask_ai_async", AsyncMock(return_value="тихо тут")) as ask, \
                patch.object(loops.agent, "deliver_message", AsyncMock(return_value=True)), \
                patch.object(loops, "add_bot_memory"):
            await loops._autonomous_post("tg", -100, 0)
        self.assertEqual(ask.await_args.kwargs["context_type"], "random")

    async def test_autonomous_post_never_writes_to_private_chat(self):
        from src import loops
        with patch.object(loops, "ask_ai_async", AsyncMock(return_value="x")) as ask, \
                patch.object(loops.agent, "deliver_message", AsyncMock(return_value=True)) as send:
            await loops._autonomous_post("tg", 42, 0)
        ask.assert_not_awaited()
        send.assert_not_awaited()

    async def test_autonomous_candidates_skip_private_chats(self):
        from src import chats, loops
        old_chats = chats._chats
        try:
            chats._chats = {
                "tg:-100": {"platform": "tg", "id": -100, "kind": "group", "title": "Кенты"},
                "tg:42": {"platform": "tg", "id": 42, "kind": "private", "title": "Личка"},
            }
            found = await loops._autonomous_candidates("tg")
            self.assertEqual([entry["id"] for entry in found], [-100])
        finally:
            chats._chats = old_chats

    def test_gpt_sol_is_paid_like_grok(self):
        from src import util
        self.assertTrue(util.is_paid_model("gpt-6.1-sol"))
        self.assertEqual(util.MODEL_PRICING["gpt-6.1-sol"]["input"],
                         util.MODEL_PRICING["grok-4.7"]["input"])
        self.assertEqual(util.MODEL_PRICING["gpt-6.1-sol"]["output"],
                         util.MODEL_PRICING["grok-4.7"]["output"])

    def test_flare_daily_limit_is_six_and_resets_next_day(self):
        from datetime import datetime
        from src import image_gen
        old_usage = image_gen._image_usage
        image_gen._image_usage = {}
        try:
            with patch.object(image_gen, "msk_now", return_value=datetime(2026, 11, 9, 12)), \
                    patch.object(image_gen, "_save_usage"):
                for _ in range(5):
                    self.assertTrue(image_gen.consume_image("tg", 777001))
                self.assertEqual(image_gen.image_remaining("tg", 777001), 1)
                self.assertTrue(image_gen.consume_image("tg", 777001))
                self.assertFalse(image_gen.consume_image("tg", 777001))
            with patch.object(image_gen, "msk_now", return_value=datetime(2026, 11, 10, 12)), \
                    patch.object(image_gen, "_save_usage"):
                self.assertEqual(image_gen.image_remaining("tg", 777001), 6)
        finally:
            image_gen._image_usage = old_usage

    def test_compact_prompt_for_short_chat(self):
        from src import ai
        self.assertTrue(ai._is_compact_chat("че делаешь", None, "default", None, None))
        self.assertFalse(ai._is_compact_chat("нарисуй мопса", None, "default", None, None))
        full = ai.build_system_prompt("tg", -100, 0)
        compact = ai.build_system_prompt("tg", -100, 0, compact=True)
        self.assertLess(len(compact), len(full) - 3000)
        self.assertIn(ai.STYLE_REFERENCE[:40], compact)
        self.assertNotIn("УТИЛИТЫ.", compact)

    def test_compact_prompt_detects_short_history_message(self):
        from src import ai
        messages = [{"role": "user",
                     "text": "[20:00] [tg] Фолз (@lolfall, id:1, msg_id:2): че"}]
        self.assertTrue(ai._is_compact_chat(None, messages, "default", None, None))
        self.assertTrue(ai._is_compact_chat(None, messages, "observer", None, None))

    def test_separator_splits_glued_capitalized_text(self):
        from src import util
        self.assertEqual(
            util.split_by_separator("ща перерисую!separateKulsh Paint 1.2"),
            ["ща перерисую", "Kulsh Paint 1.2"],
        )
        self.assertEqual(
            util.split_by_separator("one!separateTwo"),
            ["one", "Two"],
        )
        self.assertEqual(util.split_by_separator("this is separately fine"),
                         ["this is separately fine"])

    def test_wants_drawing_only_on_explicit_request(self):
        from src import util
        self.assertTrue(util.wants_drawing("перерисуй эту картинку"))
        self.assertTrue(util.wants_drawing("нарисуй мопса"))
        self.assertFalse(util.wants_drawing("давай по новой"))
        self.assertTrue(util.wants_drawing("давай по новой", has_draw_context=True))
        self.assertFalse(util.wants_drawing("ты рисуешь?", has_draw_context=True))

    def test_compact_prompt_disabled_after_drawing(self):
        from src import ai
        messages = [
            {"role": "user", "text": "[20:00] [tg] Фолз (@lolfall, id:1, msg_id:2): перерисуй"},
            {"role": "model", "text": "[нарисовал картинку] моаи"},
            {"role": "user", "text": "[20:01] [tg] Фолз (@lolfall, id:1, msg_id:3): давай по новой"},
        ]
        self.assertFalse(ai._is_compact_chat(None, messages, "default", None, None))

    async def test_paint_passes_reference_image(self):
        from src import ai
        colors = ["#ff0000", "#00ff00", "#0000ff", "#ffff00", "#ff00ff", "#00ffff"]
        circles = ",".join(
            f'{{"type":"circle","x":{i * 15},"y":{i * 12},"x2":{i * 15 + 30},'
            f'"y2":{i * 12 + 30},"fill":"{colors[i % len(colors)]}"}}'
            for i in range(30)
        )
        good = f'{{"width":800,"height":600,"background":"#ffffff","elements":[{circles}]}}'
        reference = b"\x89PNG\r\n\x1a\nfake"
        with patch.object(ai, "ask_ai_async", AsyncMock(return_value=good)) as call:
            result = await ai.ask_paint("перерисуй это", "tg", 1, 2, reference_image=reference)
        self.assertEqual(call.await_count, 1)
        self.assertIs(call.await_args.kwargs.get("image_bytes"), reference)
        self.assertIn("!draw", result)

    async def test_paint_does_not_waste_extra_request(self):
        from src import ai
        sparse = ('{"width":800,"height":600,"background":"#000000","elements":'
                  '[{"type":"rect","x":0,"y":0,"w":20,"h":20,"fill":"#ffffff"}]}')
        with patch.object(ai, "ask_ai_async", AsyncMock(return_value=sparse)) as call:
            result = await ai.ask_paint("мопс", "tg", 1, 2)
        # Одна генерация — один запрос, без дорогого второго прохода.
        self.assertEqual(call.await_count, 1)
        self.assertIn("!draw", result)

    def test_svg_does_not_connect_separate_subpaths(self):
        from PIL import Image
        from src import draw
        spec = {
            "width": 120, "height": 40, "background": "#ffffff",
            "elements": [{"type": "svg", "d": "M10 20 L40 20 M80 20 L110 20",
                          "outline": "#000000", "width": 4}],
        }
        img = Image.open(draw.render_spec(spec)).convert("RGB")
        self.assertEqual(img.getpixel((60, 20)), (255, 255, 255))
        self.assertNotEqual(img.getpixel((25, 20)), (255, 255, 255))
        self.assertNotEqual(img.getpixel((95, 20)), (255, 255, 255))

    async def test_process_drawing_accepts_native_svg(self):
        from src import draw
        result = await draw.process_drawing(
            '<svg width="80" height="80" viewBox="0 0 80 80">'
            '<rect width="80" height="80" fill="#000000"/>'
            '<circle cx="40" cy="40" r="20" fill="#ffffff"/></svg>'
        )
        self.assertIsNotNone(result.png)
        self.assertGreater(len(result.png.getvalue()), 100)

    async def test_svg_is_rendered(self):
        from src import draw
        spec = draw.svg_to_spec(
            '<svg width="200" height="120" viewBox="0 0 200 120" '
            'xmlns="http://www.w3.org/2000/svg"><rect width="100%" height="100%" fill="#102030"/>'
            '<circle cx="60" cy="60" r="30" fill="#ff0000"/>'
            '<text x="100" y="90" font-size="20" fill="#ffffff">kulsh</text></svg>'
        )
        self.assertIsNotNone(spec)
        self.assertGreaterEqual(len(spec["elements"]), 2)
        png = draw.render_spec(spec)
        self.assertGreater(len(png.getvalue()), 100)


class ImageBillingTests(unittest.IsolatedAsyncioTestCase):
    async def test_paid_image_charged_once(self):
        from src import image_gen, billing
        with patch.object(image_gen, "image_remaining", return_value=0), \
                patch.object(image_gen, "generate_image", AsyncMock(return_value=b"png")), \
                patch.object(billing, "charge_balance", return_value=True) as charge, \
                patch.object(billing, "add_credit") as refund:
            result = await image_gen.generate_for_user("tg", 555001, "auto", {"prompt": "x"})
            self.assertEqual(result, b"png")
            self.assertEqual(charge.call_args.args[2], 0.5)
            refund.assert_not_called()

    async def test_failed_paid_image_is_refunded(self):
        from src import image_gen, billing
        with patch.object(image_gen, "generate_image", AsyncMock(side_effect=RuntimeError("failed"))), \
                patch.object(billing, "charge_balance", return_value=True), \
                patch.object(billing, "add_credit") as refund:
            with self.assertRaises(RuntimeError):
                await image_gen.generate_for_user("tg", 555002, "sunburst", {"prompt": "x"})
            self.assertEqual(refund.call_args.args[2], 0.5)


class NewFeatureTests(unittest.IsolatedAsyncioTestCase):
    def test_effort_setting_and_labels(self):
        from src import util
        self.assertIn("xhigh", util.DRAW_EFFORTS)
        self.assertEqual(util.draw_effort_label("max", "ru"), "Макс")
        cfg = util.get_user_config("tg", -555, 1)
        self.assertEqual(cfg.get("draw_effort"), "medium")
        cfg["draw_effort"] = "max"
        self.assertEqual(cfg.get("draw_effort"), "max")

    def test_modes_are_gone(self):
        from src import util, ui
        cfg = util.get_user_config("tg", -600, 1)
        cfg["communication_mode"] = "assistant"
        self.assertEqual(util.get_user_config("tg", -600, 1).get("communication_mode"), "kent")
        text = ui.config_text("tg", -600, 1)
        self.assertNotIn("Режим", text)
        self.assertIn("Усилие", text)

    def test_svg_linear_gradient_is_rendered(self):
        from PIL import Image
        from src import draw
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="50" viewBox="0 0 100 50">'
            '<defs><linearGradient id="g1" x1="0" y1="0" x2="1" y2="0">'
            '<stop offset="0" stop-color="#ff0000"/>'
            '<stop offset="1" stop-color="#0000ff"/>'
            '</linearGradient></defs>'
            '<rect x="0" y="0" width="100" height="50" fill="url(#g1)"/></svg>'
        )
        spec = draw.svg_to_spec(svg)
        self.assertIsNotNone(spec)
        img = Image.open(draw.render_spec(spec)).convert("RGB")
        left = img.getpixel((5, 25))
        right = img.getpixel((95, 25))
        self.assertGreater(left[0], left[2])
        self.assertGreater(right[2], right[0])

    async def test_workspace_file_actions(self):
        from src import workspace
        workspace.write_text("tg", -777, "notes/test.txt", "line1\nline2\nline3")
        self.assertIn("line2", workspace.read_text("tg", -777, "notes/test.txt", 2, 2))
        cleaned, actions = workspace.extract_actions(
            "готово\n!files\n!read notes/test.txt 1-2\n!send notes/test.txt"
        )
        kinds = [a.kind for a in actions]
        self.assertEqual(kinds, ["send", "read", "list"])
        self.assertNotIn("!files", cleaned)
        archive = workspace.make_archive("tg", -777, "notes", "notes.zip")
        files = workspace.unpack_archive("tg", -777, archive)
        self.assertTrue(any("test.txt" in f for f in files))

    def test_page_marker_and_url_detection(self):
        from src import ai
        urls, cleaned = ai.extract_page_marker("!read_page https://example.com/a https://example.com/b")
        self.assertEqual(urls, ["https://example.com/a", "https://example.com/b"])
        self.assertEqual(cleaned, "")
        self.assertTrue(ai.wants_page_read("прочитай что там по ссылке"))
        self.assertFalse(ai.wants_page_read("просто скинь ссылку"))
        self.assertEqual(ai.extract_urls("смотри https://x.dev/page?q=1)."),
                         ["https://x.dev/page?q=1"])

    def test_stream_preview_hides_markers(self):
        from src import telegram
        visible = telegram._stream_visible("ща нарисую!separateвот\n!draw\n```json\n{}")
        self.assertNotIn("!separate", visible)
        self.assertNotIn("!draw", visible)
        self.assertNotIn("```", visible)

    def test_effort_hints_are_universal(self):
        from src import ui
        text = ui.effort_text("tg", -903, 1).casefold()
        self.assertNotIn("svg", text)
        self.assertNotIn("градиент", text)
        self.assertNotIn("вектор", text)
        self.assertIn("детализац", text)
        # Должно быть явно сказано, что это про картинки, а не про ответы ИИ.
        self.assertIn("картин", text)
        self.assertIn("ответ", text)

    def test_effort_label_mentions_images(self):
        from src import util
        label = util.tr("ru", "cfg_effort")
        self.assertIn("картин", label.casefold())
        self.assertIn("image", util.tr("en", "cfg_effort").casefold())

    def test_bare_tell_is_not_a_real_send(self):
        from src import util
        for text in ("!tell", "!tell\nкого и что написать? формат такой: `!tell <имя> :: <текст>`",
                     "!tell имя :: текст", "!tell chat :: hello"):
            _cleaned, actions = util.extract_agent_actions(text)
            self.assertEqual([a for a in actions if a.startswith("tell:")], [],
                             msg=f"должно быть отброшено: {text!r}")
        _cleaned, actions = util.extract_agent_actions("!tell Рекми :: го в доту")
        self.assertEqual(len(actions), 1)

    def test_utility_format_hints_are_scrubbed(self):
        from src import util
        out = util.scrub_stray_markers(
            "кого и что написать? формат такой: `!tell <имя> :: <текст>`"
        )
        self.assertNotIn("формат такой", out)
        self.assertNotIn("!tell", out)
        self.assertIn("написать", out)
        self.assertEqual(util.scrub_stray_markers("запусти `print(1)` и всё"),
                         "запусти `print(1)` и всё")

    def test_short_message_keeps_prompt_compact(self):
        from src import ai
        self.assertTrue(ai._is_compact_chat("хох", None, "default", None, None))
        self.assertTrue(ai._is_compact_chat("мяу", None, "default", None, None))
        self.assertFalse(ai._is_compact_chat("!tell", None, "default", None, None))
        self.assertFalse(ai._is_compact_chat("поищи погоду в москве", None, "default", None, None))

    def test_recent_history_is_attached_to_followups(self):
        from src import ai
        from src import util

        util.add_user_memory("tg_-908", "TG", "Фоллз", "lolfall", 1, "!tell", message_id=11)
        util.add_bot_memory("tg_-908", "кого и что написать?")
        captured: list[list[dict]] = []

        async def fake_chat(provider, url, api_key, model_name, messages, temp, on_delta=None):
            captured.append(messages)
            return "не нашёл такой чат", None

        async def run() -> None:
            with patch.object(ai, "_pick_auto_models", AsyncMock(return_value=["deepseek-v4.1-flash"])), \
                    patch.object(ai, "_ask_openai_chat", fake_chat):
                await ai.ask_ai_async(prompt="что там", chat_id=-908, user_id=1, platform="tg")

        import asyncio
        asyncio.run(run())
        joined = " ".join(str(m.get("content")) for m in captured[0])
        self.assertIn("!tell", joined)
        self.assertIn("кого и что написать?", joined)

    def test_tell_failure_followup_gets_context(self):
        from src import agent
        captured: list[str] = []

        async def fake_ask(**kwargs):
            captured.append(str(kwargs.get("prompt") or ""))
            return "нет такого чата, мб название не то?"

        async def run() -> str:
            with patch("src.ai.ask_ai_async", fake_ask):
                return await agent.describe_tell(
                    "tg", -909, 1, {"ok": False, "reason": "not_found"},
                    user_text="передай рекми что я занят",
                )

        import asyncio
        out = asyncio.run(run())
        self.assertEqual(out, "нет такого чата, мб название не то?")
        self.assertIn("передай рекми", captured[0])
        self.assertNotIn("!tell <", captured[0])

    def test_streaming_and_split_are_exclusive(self):
        from src import util
        cfg = util.get_user_config("tg", -905, 1)
        cfg["separate_enabled"] = True
        cfg["streaming_enabled"] = True
        self.assertFalse(util.get_user_config("tg", -905, 1)["streaming_enabled"])

    def test_prompt_contains_effort_hint(self):
        from src import ai, util
        cfg = util.get_user_config("tg", -907, 1)
        cfg["draw_effort"] = "max"
        self.assertIn("40-65", ai.build_system_prompt("tg", -907, 1))
        cfg["draw_effort"] = "low"
        self.assertIn("5-10", ai.build_system_prompt("tg", -907, 1))

    def test_workspace_writes_any_extension_and_expires_files(self):
        from src import workspace
        cleaned, actions = workspace.extract_actions(
            "!write app.py\n```python\nprint('hi')\n```"
        )
        self.assertEqual(actions[0].kind, "write")
        self.assertEqual(cleaned.strip(), "")
        for name in workspace.list_files("tg", -904):
            workspace.delete_path("tg", -904, name)
        try:
            os.remove(os.path.join(workspace.workspace_dir("tg", -904), ".index.json"))
        except OSError:
            pass
        workspace.save_upload("tg", -904, "photo.jpg", b"\x89PNGdata", "image/jpeg",
                              file_id="FILEID123", message_id=7)
        base = workspace.workspace_dir("tg", -904)
        workspace.cleanup_expired("tg", -904)
        index_path = os.path.join(base, ".index.json")
        with open(index_path, encoding="utf-8") as f:
            data = json.load(f)
        entry = data["files"]["photo.jpg"]
        self.assertEqual(entry["file_id"], "FILEID123")
        entry["used"] = time.time() - 9999
        with open(index_path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        self.assertGreaterEqual(workspace.cleanup_expired("tg", -904), 1)
        self.assertFalse(os.path.isfile(os.path.join(base, "photo.jpg")))

    def test_send_without_path_is_allowed(self):
        from src import workspace
        _, actions = workspace.extract_actions("!pack\n!send")
        kinds = [a.kind for a in actions]
        self.assertIn("send", kinds)
        self.assertEqual(actions[-1].payload, "")

    async def test_workspace_recovers_file_from_chat(self):
        from src import workspace
        from src import util as util_mod
        workspace.save_upload("ds", -906, "note.txt", b"old", "text/plain",
                              url="https://cdn.example/note.txt")
        base = workspace.workspace_dir("ds", -906)
        os.remove(os.path.join(base, "note.txt"))
        with patch.object(util_mod, "download_image_bytes", AsyncMock(return_value=b"fresh")):
            self.assertTrue(await workspace.recover_file("ds", -906, "note.txt"))
        self.assertEqual(workspace.as_bytes("ds", -906, "note.txt"), b"fresh")


class RelayMediaTests(unittest.IsolatedAsyncioTestCase):
    def test_image_catalog_has_no_2k_or_4k_models(self):
        from src import image_gen
        ids = [mid for mid in image_gen.IMAGE_MODELS]
        self.assertEqual(len(ids), 10)
        self.assertIn("gpt-image-2.5-flare", ids)
        self.assertIn("gemini-nano-banana-3", ids)
        self.assertIn("grok-imagine-image-2.0", ids)
        for mid in ids:
            self.assertNotIn("2k", mid)
            self.assertNotIn("4k", mid)
        self.assertIn("auto", image_gen.IMAGE_MODEL_CHOICES)
        self.assertIn("paint", image_gen.IMAGE_MODEL_CHOICES)
        for choice in image_gen.IMAGE_MODEL_CHOICES:
            self.assertIn(choice, image_gen.IMAGE_MODEL_HINTS["ru"])

    def test_image_prices_are_above_relay_cost(self):
        from src import image_gen
        old_usage = image_gen._image_usage
        image_gen._image_usage = {}
        try:
            rate = 90.0
            for mid, meta in image_gen.IMAGE_MODELS.items():
                cost_rub = float(meta["usd"]) * rate
                self.assertGreater(float(meta["rub"]), cost_rub, mid)
            self.assertEqual(image_gen.normalize_image_choice("flare"), "gpt-image-2.5-flare")
            self.assertEqual(image_gen.normalize_image_choice("sunburst"), "gpt-image-2.5-sunburst")
            # после бесплатной квоты бесплатная Flare стоит 0.50 ₽
            with patch.object(image_gen, "image_remaining", return_value=0):
                self.assertEqual(image_gen.image_cost("tg", 1, "auto"), 0.5)
            with patch.object(image_gen, "image_remaining", return_value=1):
                self.assertEqual(image_gen.image_cost("tg", 1, "auto"), 0.0)
            self.assertEqual(image_gen.image_cost("tg", 1, "gemini-nano-banana-3"), 6.0)
            self.assertEqual(image_gen.image_cost("tg", 1, "grok-imagine-image-2.0"), 4.0)
            self.assertEqual(image_gen.image_cost("tg", 1, "paint"), 0.0)
        finally:
            image_gen._image_usage = old_usage

    def test_video_catalog_and_prices(self):
        from src import video_gen
        self.assertEqual(set(video_gen.VIDEO_MODEL_IDS),
                         {"happywan", "muse-video-2.0", "grok-imagine-video-1.5"})
        self.assertEqual(video_gen.VIDEO_MODELS["happywan"]["rub_per_sec"], 2.0)
        self.assertEqual(video_gen.VIDEO_MODELS["muse-video-2.0"]["rub_per_sec"], 3.0)
        self.assertEqual(video_gen.VIDEO_MODELS["grok-imagine-video-1.5"]["rub_per_sec"], 4.0)
        self.assertFalse(video_gen.VIDEO_MODELS["happywan"]["input_image"])
        self.assertTrue(video_gen.VIDEO_MODELS["grok-imagine-video-1.5"]["input_image"])
        self.assertEqual(video_gen.video_seconds_for("happywan", 10), 10)
        self.assertEqual(video_gen.video_seconds_for("grok-imagine-video-1.5", 5), 6)
        self.assertEqual(video_gen.video_seconds_for("muse-video-2.0", 99), 15)
        self.assertEqual(video_gen.normalize_aspect_ratio("portrait", "happywan"), "9:16")
        self.assertEqual(video_gen.video_duration_options("auto"), (5, 10))
        self.assertEqual(video_gen.video_duration_options("grok-imagine-video-1.5"), (6, 10))

    def test_video_free_weekly_limit(self):
        from datetime import datetime
        from src import video_gen
        old_usage = video_gen._video_usage
        video_gen._video_usage = {}
        try:
            with patch.object(video_gen, "msk_now", return_value=datetime(2026, 12, 23, 12)), \
                    patch.object(video_gen, "_save_usage"):
                self.assertEqual(video_gen.video_free_remaining("tg", 9001), 1)
                self.assertEqual(video_gen.video_cost("tg", 9001, "happywan", 5), 0.0)
                self.assertTrue(video_gen.consume_free_video("tg", 9001))
                self.assertEqual(video_gen.video_free_remaining("tg", 9001), 0)
                self.assertEqual(video_gen.video_cost("tg", 9001, "happywan", 5), 10.0)
                self.assertEqual(video_gen.video_cost("tg", 9001, "muse-video-2.0", 5), 15.0)
                self.assertEqual(video_gen.video_cost("tg", 9001, "grok-imagine-video-1.5", 10), 40.0)
                self.assertFalse(video_gen.consume_free_video("tg", 9001))
            with patch.object(video_gen, "msk_now", return_value=datetime(2026, 12, 30, 12)), \
                    patch.object(video_gen, "_save_usage"):
                self.assertEqual(video_gen.video_free_remaining("tg", 9001), 1)
        finally:
            video_gen._video_usage = old_usage

    def test_video_auto_picks_free_then_grok_for_image(self):
        from datetime import datetime
        from src import video_gen
        old_usage = video_gen._video_usage
        video_gen._video_usage = {}
        try:
            with patch.object(video_gen, "msk_now", return_value=datetime(2026, 12, 23, 12)), \
                    patch("src.billing.get_balance", return_value=100.0):
                self.assertEqual(video_gen.choose_video_model("tg", 9002, "auto"), "happywan")
                self.assertEqual(
                    video_gen.choose_video_model("tg", 9002, "auto", has_image=True),
                    "grok-imagine-video-1.5",
                )
                self.assertEqual(
                    video_gen.choose_video_model("tg", 9002, "muse-video-2.0"),
                    "muse-video-2.0",
                )
        finally:
            video_gen._video_usage = old_usage

    async def test_video_generate_for_user_charges_and_refunds(self):
        from src import video_gen, billing
        with patch("src.billing.get_balance", return_value=100.0), \
                patch.object(video_gen, "video_free_remaining", return_value=0), \
                patch.object(video_gen, "generate_video", AsyncMock(return_value=b"mp4")), \
                patch.object(billing, "charge_balance", return_value=True) as charge, \
                patch.object(billing, "add_credit") as refund, \
                patch.object(billing, "get_balance", return_value=100.0):
            out = await video_gen.generate_for_user(
                "tg", 9003, "muse-video-2.0", {"prompt": "x", "seconds": 5},
            )
            self.assertEqual(out, b"mp4")
            self.assertEqual(charge.call_args.args[2], 15.0)
            refund.assert_not_called()
        with patch("src.billing.get_balance", return_value=100.0), \
                patch.object(video_gen, "video_free_remaining", return_value=0), \
                patch.object(video_gen, "generate_video", AsyncMock(side_effect=RuntimeError("fail"))), \
                patch.object(billing, "add_credit") as refund, \
                patch.object(billing, "get_balance", return_value=100.0):
            with patch.object(billing, "charge_balance", return_value=True) as charge:
                with self.assertRaises(RuntimeError):
                    await video_gen.generate_for_user("tg", 9004, "grok-imagine-video-1.5",
                                                      {"prompt": "x", "seconds": 6})
                self.assertEqual(charge.call_args.args[2], 24.0)
                self.assertEqual(refund.call_args.args[2], 24.0)

    def test_video_marker_is_parsed(self):
        from src import video_gen
        text = 'ща сделаю!separateвот так\n!video\n```json\n{"prompt":"кот летит","seconds":10,"aspect_ratio":"9:16"}\n```\nдержи'
        spec, before, after = video_gen.extract_video_parts(text)
        self.assertIsNotNone(spec)
        self.assertEqual(spec["seconds"], 10)
        self.assertEqual(spec["aspect_ratio"], "9:16")
        self.assertIn("сделаю", before)
        self.assertIn("держи", after)


class ImageFlowTests(unittest.IsolatedAsyncioTestCase):
    async def _run_tg_image(self, answer: str, user_images=None, user_text="нарисуй город",
                            caption_reply="нарисовал что получилось"):
        from types import SimpleNamespace
        from src import telegram, image_gen, util
        chat_id = -992001
        user_id = 1
        png = b"\x89PNG\r\n\x1a\n" + b"0" * 16
        photos: list[tuple] = []

        async def fake_send_photo(*args, **kwargs):
            photos.append((args, kwargs))
            return SimpleNamespace(photo=[SimpleNamespace(file_id="OWN_FID")], message_id=77)

        bot = SimpleNamespace(
            send_message=AsyncMock(return_value=SimpleNamespace(message_id=55)),
            edit_message_text=AsyncMock(),
            delete_message=AsyncMock(),
            send_photo=AsyncMock(side_effect=fake_send_photo),
            send_chat_action=AsyncMock(),
        )
        msg = SimpleNamespace(
            message_id=10, text=user_text, caption=None,
            chat=SimpleNamespace(id=chat_id, type="private"),
            reply_to_message=None,
            from_user=SimpleNamespace(id=user_id, full_name="Test", username="test", is_bot=False),
        )
        util.get_chat_memory(f"tg_{chat_id}").clear()
        util.chat_media_history[f"tg_{chat_id}"].clear()
        with patch.object(telegram, "tg_bot", bot), \
                patch.object(telegram, "_handle_reaction_markers", AsyncMock(return_value=(answer, []))), \
                patch.object(telegram, "send_rich_message", AsyncMock(return_value=True)), \
                patch.object(telegram, "send_tg_html", AsyncMock(return_value=True)), \
                patch.object(telegram, "typing_with_delay_tg", AsyncMock()), \
                patch.object(telegram, "InputFile", lambda *a, **kw: SimpleNamespace()), \
                patch.object(telegram, "ask_image_caption", AsyncMock(return_value=caption_reply)) as cap, \
                patch.object(image_gen, "generate_for_user", AsyncMock(return_value=png)) as gen, \
                patch.object(image_gen, "image_can_generate", return_value=True):
            await telegram.send_tg_ai_response(msg, chat_id, user_id, answer, user_text=user_text,
                                               user_images=user_images)
        return gen, photos, chat_id, png, cap

    async def test_generate_ignores_unrelated_chat_photo(self):
        from src import util
        answer = ('!image\n```json\n{"prompt":"ночной киберпанк город","aspect_ratio":"16:9","edit":false}'
                  '\n```\nвот держи')
        gen, photos, chat_id, png, cap = await self._run_tg_image(answer, user_images=[b"OLD_PHOTO"])
        # фото из чата/реплая не уходит в генерацию, если edit=false
        self.assertEqual(gen.call_args.args[4], [])
        self.assertEqual(gen.call_args.args[3]["prompt"], "ночной киберпанк город")
        # подпись переписана текстовой моделью после просмотра результата
        self.assertTrue(photos)
        self.assertEqual(photos[0][1].get("caption"), "нарисовал что получилось")
        self.assertEqual(cap.await_args.args[3], png)
        # своя картинка попала в историю медиа
        last = util.chat_media_history[f"tg_{chat_id}"][-1]
        self.assertEqual(last.get("file_id"), "OWN_FID")

    async def test_edit_uses_attached_photo(self):
        answer = '!image\n```json\n{"prompt":"перерисуй в аниме","edit":true}\n```\nготово'
        gen, photos, *_ = await self._run_tg_image(answer, user_images=[b"ATTACHED"],
                                                   user_text="перерисуй это в аниме")
        self.assertEqual(gen.call_args.args[4], [b"ATTACHED"])

    async def test_caption_model_receives_generated_image(self):
        from src import ai
        captured: dict = {}

        async def fake_ask(**kw):
            captured.update(kw)
            return "подпись по факту"

        with patch.object(ai, "ask_ai_async", fake_ask):
            out = await ai.ask_image_caption("tg", 1, 2, b"\x89PNG\r\n\x1a\ndata",
                                             "старая подпись", "нарисуй кота", "ru")
        self.assertEqual(out, "подпись по факту")
        self.assertEqual(captured.get("image_bytes"), b"\x89PNG\r\n\x1a\ndata")
        self.assertIn("старая подпись", captured.get("prompt", ""))

    def test_reference_intent_detection(self):
        from src import util
        self.assertTrue(util.wants_reference_image("перерисуй это в аниме"))
        self.assertTrue(util.wants_reference_image("сделай в стиле этого фото"))
        self.assertFalse(util.wants_reference_image("нарисуй красивый закат"))
        self.assertFalse(util.wants_reference_image("нарисуй киберпанк город"))

    def test_video_and_image_plain_prompt_fallback(self):
        from src import video_gen, image_gen
        self.assertTrue(video_gen.extract_video_parts("!video мопс говорит привет бро")[0])
        spec, before, after = video_gen.extract_video_parts(
            "ща\n!video\nмопс говорит привет бро\n\nдержи"
        )
        self.assertEqual(spec["prompt"], "мопс говорит привет бро")
        self.assertIn("держи", after)
        ispec, _, _ = image_gen.extract_image_parts("!image ночной киберпанк город\n\nвот")
        self.assertEqual(ispec["prompt"], "ночной киберпанк город")

    def test_wants_video_detection(self):
        from src import util
        self.assertTrue(util.wants_video("сделай видео с мопсом"))
        self.assertTrue(util.wants_video("сгенерируй ролик про кота"))
        self.assertFalse(util.wants_video("по новой давай"))
        self.assertFalse(util.wants_video("нарисуй кота"))

    def test_generic_media_prompt_detection(self):
        from src import util
        self.assertTrue(util.is_generic_media_prompt("крутой динамичный видос по твоему промпту"))
        self.assertTrue(util.is_generic_media_prompt("придумай сам что-нибудь крутое"))
        self.assertFalse(util.is_generic_media_prompt(
            "мопс в солнечных очках танцует на пляже, реалистичное видео"
        ))

    def test_compact_prompt_has_video_json_format(self):
        from src import ai
        comp = ai.build_system_prompt("tg", -123, 1, compact=True)
        self.assertIn("!video", comp)
        self.assertIn("seconds", comp)
        self.assertIn("aspect_ratio", comp)
        self.assertIn("input_image", comp)

    async def _run_tg_forced_video(self, answer: str, user_text: str, chat_id: int):
        from types import SimpleNamespace
        from src import telegram
        util = __import__("src.util", fromlist=["util"])
        util.chat_media_history[f"tg_{chat_id}"].clear()
        msg = SimpleNamespace(
            message_id=12, text=user_text, caption=None,
            chat=SimpleNamespace(id=chat_id, type="private"),
            reply_to_message=None,
            from_user=SimpleNamespace(id=1, full_name="Test", username="test", is_bot=False),
        )
        bot = SimpleNamespace(
            send_message=AsyncMock(return_value=SimpleNamespace(message_id=55)),
            edit_message_text=AsyncMock(),
            delete_message=AsyncMock(),
            send_photo=AsyncMock(),
            send_chat_action=AsyncMock(),
        )
        with patch.object(telegram, "tg_bot", bot), \
                patch.object(telegram, "send_rich_message", AsyncMock(return_value=True)), \
                patch.object(telegram, "send_tg_html", AsyncMock(return_value=True)), \
                patch.object(telegram, "typing_with_delay_tg", AsyncMock()), \
                patch.object(telegram, "InputFile", lambda *a, **kw: SimpleNamespace()), \
                patch.object(telegram, "_handle_reaction_markers", AsyncMock(return_value=(answer, []))), \
                patch.object(telegram, "_schedule_video_tg") as sched:
            await telegram.send_tg_ai_response(msg, chat_id, 1, answer, user_text=user_text)
        return sched

    async def test_explicit_video_request_forces_generation(self):
        chat_id = -992003
        sched = await self._run_tg_forced_video(
            "ок, ща", "сделай видео мопса который говорит привет бро", chat_id,
        )
        sched.assert_called_once()
        spec = sched.call_args.args[3]
        self.assertIn("мопса", spec["prompt"])

    async def test_video_redo_uses_previous_request(self):
        from src import util
        chat_id = -992004
        util.add_user_memory(f"tg_{chat_id}", "TG", "Фоллз", "lolfall", 1,
                             "сделай видео мопса который говорит привет бро")
        util.add_bot_memory(f"tg_{chat_id}", "[сгенерировал видео] вот")
        sched = await self._run_tg_forced_video(
            "мопс который говорит привет бро, мемный стиль", "по новой давай", chat_id,
        )
        sched.assert_called_once()
        spec = sched.call_args.args[3]
        self.assertIn("мопса", spec["prompt"])
        self.assertNotIn("по новой", spec["prompt"])


class SearchRankingTests(unittest.IsolatedAsyncioTestCase):
    def test_search_terms_and_short_word_boundary(self):
        from src import ai
        self.assertIn("ии", ai._search_terms("последние новости про ии"))
        self.assertEqual(ai._term_weight("ии", "новости россии и события"), 0.0)
        self.assertEqual(ai._term_weight("ии", "новости про ии сегодня"), 1.0)

    def test_rank_puts_relevant_first(self):
        from src import ai
        hits = [
            {"title": "Курс доллара", "url": "https://bank.ru/usd", "snippet": "курс валют"},
            {"title": "Погода в Москве", "url": "https://meteo.ru/moscow", "snippet": "прогноз погоды"},
            {"title": "Погода в Казани", "url": "https://meteo.ru/kazan", "snippet": "прогноз"},
        ]
        ranked = ai._rank_search_hits(hits, "погода в москве", 2)
        self.assertEqual(ranked[0]["url"], "https://meteo.ru/moscow")
        # один домен — не больше двух, но здесь его один результат
        self.assertEqual(len(ranked), 2)

    async def test_web_search_dedupes_and_ranks(self):
        from src import ai
        fake_raw = [
            {"title": "Илон Маск — Википедия", "url": "https://ru.wikipedia.org/wiki/Маск",
             "snippet": "Илон Маск предприниматель", "source": "wiki"},
            {"title": "Погода в Москве", "url": "https://meteo.ru/moscow",
             "snippet": "дождь", "source": "ddg"},
            {"title": "Илон Маск — Википедия", "url": "https://ru.wikipedia.org/wiki/Маск/",
             "snippet": "дубль", "source": "bing"},
        ]
        with patch.object(ai, "_search_sources", AsyncMock(return_value=fake_raw)), \
                patch.object(ai, "_enrich_results_with_pages", AsyncMock()) as enrich:
            res = await ai.web_search("илон маск", max_results=2)
        self.assertEqual(len(res), 2)
        self.assertIn("Илон Маск", res[0]["title"])
        self.assertEqual([r["url"] for r in res].count("https://ru.wikipedia.org/wiki/Маск"), 1)
        enrich.assert_awaited_once()

    def test_format_search_results_includes_excerpt(self):
        from src import ai
        txt = ai.format_search_results(
            [{"title": "T", "url": "https://x", "snippet": "s", "excerpt": "E"}]
        )
        self.assertIn("Фрагмент со страницы", txt)
        self.assertIn("https://x", txt)


class UncensoredAndLogsTests(unittest.IsolatedAsyncioTestCase):
    def test_models_in_separate_localized_group(self):
        from src import util
        self.assertEqual(util.MODEL_GROUPS[-1][0], util.UNCENSORED_GROUP)
        self.assertEqual(set(util.MODEL_GROUPS[-1][1]), set(util.ABLITERATED_MODELS))
        self.assertEqual(set(util.ABLITERATED_MODELS),
                         {"glm-5.3-flash-abliterated", "deepseek-v4.1-flash-1214-abliterated"})
        for m in util.ABLITERATED_MODELS:
            self.assertIn(m, util.MODEL_LIST)
            self.assertTrue(util.is_paid_model(m))
            ru = util.model_display_name(m, "ru")
            en = util.model_display_name(m, "en")
            self.assertIn("Без цензуры", ru)
            self.assertIn("Uncensored", en)
            self.assertNotIn("Abliterated", ru)
            self.assertNotIn("Abliterated", en)
        self.assertEqual(util.model_group_label(util.UNCENSORED_GROUP, "ru"), "Без цензуры")
        self.assertEqual(util.model_group_label(util.UNCENSORED_GROUP, "en"), "Uncensored")
        self.assertEqual(util.ABLITERATED_PROVIDERS["glm-5.3-flash-abliterated"], ("etageone",))
        self.assertEqual(util.ABLITERATED_PROVIDERS["deepseek-v4.1-flash-1214-abliterated"],
                         ("relay", "etageone"))
        self.assertEqual(
            util.PROVIDER_MODEL_IDS[("etageone", "deepseek-v4.1-flash-1214-abliterated")],
            "deepseek-v4.1-flash-1017-abliterated",
        )

    async def test_abliterated_router_falls_back_and_trims_context(self):
        from src import ai
        calls: list[tuple[str, str, list[dict]]] = []

        async def fake_chat(provider, url, api_key, model_name, messages, temp, on_delta=None):
            calls.append((provider, model_name, messages))
            if provider == "relay":
                return None, None
            return "готово", None

        hist = [{"role": "user", "text": ("x" * 5000) + f" #{i}"} for i in range(8)]
        with patch.object(ai, "RELAY_FAST_API_KEY", "test-relay"), \
                patch.object(ai, "ETAGEONE_API_KEY", "test-etage"), \
                patch.object(ai, "has_balance_for_paid", return_value=True), \
                patch.object(ai, "charge_balance", return_value=True), \
                patch.object(ai, "_note_request"), \
                patch.object(ai, "_ask_openai_chat", fake_chat):
            out = await ai.ask_ai_async(
                prompt="привет", messages=hist,
                model_override="deepseek-v4.1-flash-1214-abliterated",
                chat_id=-100, user_id=1, platform="tg", context_type="default",
            )
        self.assertEqual(out, "готово")
        self.assertEqual([(p, m) for p, m, _ in calls],
                         [("relay", "deepseek-v4.1-flash-1214-abliterated"),
                          ("etageone", "deepseek-v4.1-flash-1017-abliterated")])
        sent = calls[-1][2]
        non_system = [m for m in sent if m.get("role") != "system"]
        self.assertLessEqual(len(non_system), 6)
        for m in non_system:
            self.assertIsInstance(m.get("content"), str)
            self.assertLessEqual(len(m["content"]), 1200)

        calls.clear()
        with patch.object(ai, "RELAY_FAST_API_KEY", "test-relay"), \
                patch.object(ai, "ETAGEONE_API_KEY", "test-etage"), \
                patch.object(ai, "has_balance_for_paid", return_value=True), \
                patch.object(ai, "charge_balance", return_value=True), \
                patch.object(ai, "_note_request"), \
                patch.object(ai, "_ask_openai_chat", fake_chat):
            out2 = await ai.ask_ai_async(
                prompt="привет", messages=hist,
                model_override="glm-5.3-flash-abliterated",
                chat_id=-100, user_id=1, platform="tg", context_type="default",
            )
        self.assertEqual(out2, "готово")
        self.assertEqual([(p, m) for p, m, _ in calls], [("etageone", "glm-5.3-flash-abliterated")])

    def test_uncensored_trim_keeps_fresh_image_but_drops_old(self):
        from src import ai
        contents = [
            {"role": "user", "parts": [{"text": "старое фото"},
                                       {"inline_data": {"mime_type": "image/jpeg", "data": "OLD"}}]},
            {"role": "model", "parts": [{"text": "ок"}]},
            {"role": "user", "parts": [{"text": "[с медиа: фото]"},
                                       {"inline_data": {"mime_type": "image/jpeg", "data": "FRESH"}}]},
        ]
        trimmed, _ctx = ai._trim_uncensored_payload(contents, "base", "tg", -100, 1, None)
        self.assertEqual(trimmed[-1]["parts"][-1],
                         {"inline_data": {"mime_type": "image/jpeg", "data": "FRESH"}})
        old_parts = trimmed[0]["parts"]
        self.assertTrue(all("inline_data" not in p for p in old_parts))

    def test_asks_about_recent_media_detection(self):
        from src import util
        self.assertTrue(util.asks_about_recent_media("посмотри фото еблан"))
        self.assertTrue(util.asks_about_recent_media("что на этом фото?"))
        self.assertTrue(util.asks_about_recent_media("глянь скрин"))
        self.assertTrue(util.asks_about_recent_media("что там на картинке"))
        self.assertTrue(util.asks_about_recent_media("look at this image"))
        self.assertFalse(util.asks_about_recent_media("подумай"))
        self.assertFalse(util.asks_about_recent_media("нарисуй кота"))
        self.assertFalse(util.asks_about_recent_media("расскажи анекдот"))
        self.assertFalse(util.asks_about_recent_media("какая погода завтра"))

    def test_recent_media_for_followup(self):
        from src import util
        chat_key = "tg_-992010"
        util.get_chat_memory(chat_key).clear()
        util.chat_media_history[chat_key].clear()
        util.add_user_memory(chat_key, "TG", "Follz", "lolfall", 1,
                             "[медиа без подписи] [с медиа: фото]", ["photo"], message_id=555)
        util.add_media_history(chat_key, None, "photo", "Follz",
                               file_id="fid1", caption="", message_id=555)
        util.add_bot_memory(chat_key, "чё там у тебя")
        util.add_user_memory(chat_key, "TG", "Follz", "lolfall", 1, "подумай", message_id=556)
        # короткое продолжение сразу после своего фото — того же отправителя
        hit = util.recent_media_for_followup(chat_key, "Follz", "подумай")
        self.assertIsNotNone(hit)
        self.assertEqual(hit["message_id"], 555)
        # чужое короткое продолжение без явной просьбы фото не подтягиваем
        self.assertIsNone(util.recent_media_for_followup(chat_key, "Other", "подумай"))
        # явная просьба посмотреть фото — любого отправителя
        self.assertIsNotNone(util.recent_media_for_followup(chat_key, "Other", "посмотри фото"))
        # далеко в истории фото больше не подмешиваем
        for i in range(15):
            util.add_user_memory(chat_key, "TG", "Follz", "lolfall", 1,
                                 f"болтовня {i}", message_id=600 + i)
        self.assertIsNone(util.recent_media_for_followup(chat_key, "Other", "посмотри фото"))
        util.get_chat_memory(chat_key).clear()
        util.chat_media_history[chat_key].clear()

    def test_discord_logs_fit_2000_limit(self):
        from src import discord_cmds
        long_tail = "\n".join(f"2026-12-24 10:00:{i:02d} | INFO | " + "x" * 200 for i in range(20))
        with patch.object(discord_cmds, "read_log_tail", return_value=long_tail):
            content, path = discord_cmds.build_ds_logs_content("ru")
        self.assertLessEqual(len(content), 2000)
        self.assertTrue(content.startswith("```") or "\n```\n" in content or "```" in content)
        self.assertTrue(path.endswith("bot.log"))
        with patch.object(discord_cmds, "read_log_tail", return_value="short tail"):
            content_en, _ = discord_cmds.build_ds_logs_content("en")
        self.assertLessEqual(len(content_en), 2000)
        self.assertIn("short tail", content_en)


if __name__ == "__main__":
    unittest.main()
