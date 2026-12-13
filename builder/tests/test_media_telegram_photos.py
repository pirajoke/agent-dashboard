"""Telegram post artwork is retained from the public embed through the dashboard API."""

import html
from pathlib import Path
import tempfile
import unittest

from dashboard_builder import media_factory


PREVIEW_URL = "https://cdn4.telesco.pe/file/article-cover.jpg?width=640&fit=crop"
PHOTO_URL = "https://cdn5.telesco.pe/file/telegram-photo.jpg"
AVATAR_URL = "https://cdn4.telesco.pe/file/channel-avatar.jpg"


def preview_image(url):
    return (
        '<a class="tgme_widget_message_link_preview" href="https://example.com/article">'
        f'<i class="link_preview_image" style="background-image:url(\'{html.escape(url)}\');'
        'padding-top:66.625%"></i></a>'
    )


def post_html(artwork=""):
    return f'''
    <div class="tgme_widget_message_wrap">
      <div class="tgme_widget_message text_not_supported_wrap" data-post="technoosingularity/1244">
        <a class="tgme_widget_message_user_photo"><img src="{AVATAR_URL}"></a>
        {artwork}
        <div class="tgme_widget_message_text js-message_text">Inscription</div>
        <div class="tgme_widget_message_footer">
          <time datetime="2026-12-11T12:00:00+00:00"></time>
          <span class="tgme_widget_message_views">123</span>
        </div>
      </div>
    </div>
    '''


class TelegramPhotoTests(unittest.TestCase):
    def test_picks_post_image_over_link_preview_and_channel_avatar(self):
        art = preview_image(PREVIEW_URL)
        attached = (
            '<a class="tgme_widget_message_photo_wrap grouped_media_helper" '
            f'style="width:800px;background-image:url(\'{PHOTO_URL}\')"></a>'
        )
        for artwork, expected in ((art, PREVIEW_URL), (art + attached, PHOTO_URL)):
            with self.subTest(expected=expected):
                post = media_factory.parse_telegram_html(post_html(artwork))["posts"][0]
                self.assertEqual(post.get("thumbnail_url"), expected)

    def test_ignores_channel_avatar_and_unsafe_preview_origins(self):
        for artwork in (
            "",
            preview_image("http://cdn4.telesco.pe/file/plain.jpg"),
            preview_image("https://example.com/file/outside.jpg"),
            preview_image("https://cdn4.telesco.pe.example.com/file/lookalike.jpg"),
        ):
            with self.subTest(artwork=artwork):
                post = media_factory.parse_telegram_html(post_html(artwork))["posts"][0]
                self.assertIsNone(post.get("thumbnail_url"))

    def test_collected_image_survives_subsequent_updates_without_artwork(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            db = root / "factory.db"
            corp_media = root / "corp-media"
            corp_media.mkdir()
            for artwork in (preview_image(PREVIEW_URL), ""):
                result = media_factory.collect(
                    db_path=db,
                    pages=1,
                    corp_media_dir=corp_media,
                    tg_opener=lambda _url: post_html(artwork),
                    news_overview_fn=lambda: {"state": "not_configured"},
                    post_metrics_fn=lambda: {"state": "not_configured"},
                )
                self.assertEqual(result["sources"]["telegram"]["status"], "ok")
            media_factory.create_publication(
                {"platform": "telegram", "url": "https://t.me/technoosingularity/1244", "title": "Reviewed"},
                db_path=db,
            )
            publications = media_factory.overview(platform="telegram", db_path=db)["publications"]
            self.assertEqual(len(publications), 1)
            post = publications[0]
            self.assertEqual(post.get("thumbnail_url"), PREVIEW_URL)
            self.assertEqual(post["views"], 123)
            detail = media_factory.detail(post["id"], db_path=db)
            self.assertEqual(detail["publication"].get("thumbnail_url"), PREVIEW_URL)
