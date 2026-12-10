import base64
import unittest
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendRichMessage
from PIL import Image

from menu import screen, show_screen
from ui_v2 import encode_avatar, profile_widget, rich_html, widget_fits


def mock_message(*, widget=None, photo=None):
    return SimpleNamespace(
        chat=SimpleNamespace(id=123),
        widget=widget,
        photo=photo,
        bot=SimpleNamespace(send_widget=AsyncMock()),
        answer=AsyncMock(),
        answer_rich=AsyncMock(),
        edit_text=AsyncMock(),
        delete=AsyncMock(),
        edit_reply_markup=AsyncMock(),
    )


class RichLayoutTests(unittest.TestCase):
    def test_shop_has_native_divider_and_footer(self):
        text, _ = screen("shop")
        html = rich_html("shop", text)
        self.assertIn("<hr/>", html)
        self.assertIn("<h3>", html)
        self.assertIn("<footer>Продажи пока закрыты.</footer>", html)

    def test_profile_widget_escapes_names_and_uses_theme(self):
        profile = SimpleNamespace(display_name="<script>", username="x&y")
        html = profile_widget(profile)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("@x&amp;y", html)
        self.assertNotIn("<script>", html)
        self.assertIn("--tg-theme-section-separator-color", html)
        self.assertTrue(widget_fits(html))

    def test_small_avatar(self):
        buf = BytesIO()
        Image.new("RGBA", (150, 150), (50, 100, 150, 128)).save(buf, "PNG")
        uri = encode_avatar(buf.getvalue())
        self.assertTrue(uri.startswith("data:image/jpeg;base64,"))
        with Image.open(BytesIO(base64.b64decode(uri.split(",", 1)[1]))) as image:
            self.assertLessEqual(max(image.size), 64)
        self.assertTrue(widget_fits(profile_widget(None, uri)))
        self.assertIsNone(encode_avatar(b"invalid image"))

    def test_oversized_widget_uses_placeholder(self):
        self.assertFalse(widget_fits("a" * 32769))
        html = profile_widget(None, "data:image/jpeg;base64," + "a" * 33000)
        self.assertIn("placeholder", html)
        self.assertNotIn("<img", html)


class NavigationTests(unittest.IsolatedAsyncioTestCase):
    async def test_shop_edits_rich_message(self):
        message = mock_message()
        await show_screen(message, "shop", edit=True)
        args = message.edit_text.await_args.kwargs
        self.assertIn("<hr/>", args["rich_message"].html)
        message.answer.assert_not_awaited()

    async def test_widget_replaces_message_and_keeps_native_buttons(self):
        message = mock_message()
        await show_screen(message, "profile", linked="123", edit=True, widgets_enabled=True)
        args = message.bot.send_widget.await_args.kwargs
        self.assertFalse(args["allow_queries"])
        self.assertFalse(args["is_shared"])
        self.assertTrue(args["protect_content"])
        self.assertTrue(args["reply_markup"].inline_keyboard)
        message.delete.assert_awaited_once()

    async def test_widget_to_shop_replaces_message(self):
        message = mock_message(widget=object())
        await show_screen(message, "shop", edit=True)
        message.answer_rich.assert_awaited_once()
        message.delete.assert_awaited_once()
        message.edit_text.assert_not_awaited()

    async def test_rich_rejection_uses_classic(self):
        message = mock_message()
        message.answer_rich.side_effect = TelegramBadRequest(
            method=SendRichMessage(chat_id=123, rich_message={"html": "<p>x</p>"}),
            message="Bad Request: unsupported method",
        )
        await show_screen(message, "shop")
        message.answer.assert_awaited_once()

    async def test_widget_rejection_retries_with_same_avatar(self):
        message = mock_message()
        message.bot.send_widget.side_effect = [
            TelegramBadRequest(method=SendRichMessage(chat_id=123, rich_message={"html": "<p>x</p>"}),
                               message="Bad Request: invalid widget"),
            SimpleNamespace(widget=object()),
        ]
        buf = BytesIO()
        Image.new("RGB", (64, 64), "blue").save(buf, "PNG")
        avatar = encode_avatar(buf.getvalue())
        await show_screen(message, "profile", linked="123", avatar_data=avatar, edit=True, widgets_enabled=True)
        self.assertEqual(message.bot.send_widget.await_count, 2)
        for call in message.bot.send_widget.await_args_list:
            self.assertIn(avatar, call.kwargs["html"])
            self.assertEqual(call.kwargs["width"], 340)
        message.delete.assert_awaited_once()

    async def test_both_widget_attempts_rejected_use_rich_profile(self):
        message = mock_message()
        message.bot.send_widget.side_effect = TelegramBadRequest(
            method=SendRichMessage(chat_id=123, rich_message={"html": "<p>x</p>"}),
            message="Bad Request: unsupported method",
        )
        await show_screen(message, "profile", linked="123", widgets_enabled=True)
        self.assertEqual(message.bot.send_widget.await_count, 2)
        message.answer_rich.assert_awaited_once()

    async def test_default_profile_skips_widgets_and_requests_small_preview(self):
        message = mock_message()
        profile = SimpleNamespace(username="Player", display_name="Player",
                                  avatar="https://tr.rbxcdn.com/avatar.png")
        await show_screen(message, "profile", linked="123", profile=profile)
        message.bot.send_widget.assert_not_awaited()
        preview = message.answer.await_args.kwargs["link_preview_options"]
        self.assertTrue(preview.prefer_small_media)
        self.assertEqual(preview.url, profile.avatar)

    async def test_default_profile_without_avatar_keeps_rich_text(self):
        message = mock_message()
        await show_screen(message, "profile", linked="123")
        message.bot.send_widget.assert_not_awaited()
        message.answer_rich.assert_awaited_once()

    def test_help_has_no_interface_switch_commands(self):
        text, _ = screen("help")
        self.assertNotIn("/classic", text)
        self.assertNotIn("/modern", text)
        self.assertNotIn("@gmail", text)


if __name__ == "__main__":
    unittest.main()
