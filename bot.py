import asyncio
import html
import json
import os
import re
import httpx
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.enums import ParseMode
from aiogram.types import (
    Message,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    InputMediaPhoto,
)
from aiogram.filters import CommandStart

BOT_TOKEN = os.getenv("BOT_TOKEN")
DELETE_AFTER_SECONDS = 600  # 10 minutes

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

TIKTOK_REGEX = r"(https?://(?:www\.|vm\.|vt\.|m\.)?tiktok\.com/\S+)"


def fix_url(url: str | None) -> str | None:
    if not url:
        return None
    return url if url.startswith("http") else f"https://www.tikwm.com{url}"


def format_number(num: int) -> str:
    if num >= 1_000_000:
        return f"{num / 1_000_000:.1f}M"
    if num >= 1_000:
        return f"{num / 1_000:.1f}K"
    return str(num)


def format_duration(seconds: int | None) -> str:
    if not seconds:
        return "0:00"
    mins, secs = divmod(int(seconds), 60)
    return f"{mins}:{secs:02d}"


async def fetch_tiktok_data(tiktok_url: str) -> dict:
    async with httpx.AsyncClient(timeout=30.0) as client:
        for attempt in range(2):
            res = await client.post(
                "https://www.tikwm.com/api/",
                data={"url": tiktok_url, "hd": 1},
            )
            data = res.json()
            if data.get("data"):
                v = data["data"]
                images = [fix_url(img) for img in v.get("images", []) if img]
                return {
                    "type": "images" if images else "video",
                    "source_url": tiktok_url,
                    "title": v.get("title", "").strip(),
                    "username": v.get("author", {}).get("unique_id", "unknown"),
                    "duration": format_duration(v.get("duration", 0)),
                    "views": v.get("play_count", 0),
                    "likes": v.get("digg_count", 0),
                    "comments": v.get("comment_count", 0),
                    "thumbnail": fix_url(v.get("cover")),
                    "video_hd": fix_url(v.get("hdplay") or v.get("play")),
                    "video_sd": fix_url(v.get("play") or v.get("wmplay")),
                    "music": fix_url(v.get("music")),
                    "images": images,
                }
            if attempt == 0:
                await asyncio.sleep(1.5)

    raise ValueError("Video not found! Please check if the link is valid or if the video is private.")


async def auto_delete_message(chat_id: int, message_id: int, delay: int):
    await asyncio.sleep(delay)
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
    except Exception:
        pass


async def send_media_to_chat_id(chat_id: int, tiktok_url: str, reply_to_message_id: int | None = None):
    """Sends full TikTok video/images directly to any Telegram chat_id"""
    status_msg = await bot.send_message(
        chat_id=chat_id,
        text="⏳ <b>Processing your TikTok link...</b>",
        parse_mode=ParseMode.HTML,
        reply_to_message_id=reply_to_message_id,
    )

    try:
        info = await fetch_tiktok_data(tiktok_url)
        video_url = info["video_hd"]
        music_url = info["music"]

        username = html.escape(info["username"])
        title = html.escape(info["title"])
        if len(title) > 120:
            title = title[:120] + "..."

        views = format_number(info["views"])
        likes = format_number(info["likes"])
        comments = format_number(info["comments"])

        title_line = f"📝 <b>Caption:</b> {title}\n" if title else ""
        caption = (
            f"🎬 <b>Author:</b> @{username}\n"
            f"{title_line}"
            f"👁 <b>Views:</b> {views}  |  ❤️ <b>Likes:</b> {likes}  |  💬 <b>Comments:</b> {comments}\n\n"
            f"⏳ <i>This video will be auto-deleted in 10 minutes.</i>"
        )

        buttons = []
        if music_url:
            buttons.append([InlineKeyboardButton(text="🎵 Download Audio (MP3)", url=music_url)])
        keyboard = InlineKeyboardMarkup(inline_keyboard=buttons) if buttons else None

        # Photo Slideshow
        if info["type"] == "images":
            images = info["images"]
            await status_msg.edit_text(
                f"📤 <b>Uploading {len(images)} images...</b>",
                parse_mode=ParseMode.HTML,
            )
            for i in range(0, len(images), 10):
                chunk = images[i : i + 10]
                media_group = []
                for idx, img_url in enumerate(chunk):
                    if i == 0 and idx == 0:
                        media_group.append(
                            InputMediaPhoto(media=img_url, caption=caption, parse_mode=ParseMode.HTML)
                        )
                    else:
                        media_group.append(InputMediaPhoto(media=img_url))

                sent_album = await bot.send_media_group(chat_id=chat_id, media=media_group)
                for m in sent_album:
                    asyncio.create_task(
                        auto_delete_message(m.chat.id, m.message_id, DELETE_AFTER_SECONDS)
                    )

            if keyboard:
                sent_audio = await bot.send_message(
                    chat_id=chat_id,
                    text="🎶 <b>Audio:</b>",
                    parse_mode=ParseMode.HTML,
                    reply_markup=keyboard,
                )
                asyncio.create_task(
                    auto_delete_message(sent_audio.chat.id, sent_audio.message_id, DELETE_AFTER_SECONDS)
                )

            await status_msg.delete()
            return

        # Standard Video
        await status_msg.edit_text("📤 <b>Uploading HD video...</b>", parse_mode=ParseMode.HTML)

        try:
            sent_video = await bot.send_video(
                chat_id=chat_id,
                video=video_url,
                caption=caption,
                parse_mode=ParseMode.HTML,
                reply_markup=keyboard,
                supports_streaming=True,
            )
        except Exception:
            fallback_kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="📥 Download HD Video (Direct)", url=video_url)],
                    *buttons,
                ]
            )
            sent_video = await bot.send_message(
                chat_id=chat_id,
                text=f"⚠️ <b>Video is larger than 20MB for direct Telegram upload.</b>\n\n{caption}",
                parse_mode=ParseMode.HTML,
                reply_markup=fallback_kb,
            )

        await status_msg.delete()

        asyncio.create_task(
            auto_delete_message(sent_video.chat.id, sent_video.message_id, DELETE_AFTER_SECONDS)
        )

    except Exception as e:
        err_text = html.escape(str(e))
        await status_msg.edit_text(
            f"❌ <b>Failed to download video.</b>\n<code>{err_text}</code>",
            parse_mode=ParseMode.HTML,
        )


@dp.message(CommandStart())
async def cmd_start(message: Message):
    user_name = html.escape(message.from_user.first_name or "there")
    welcome_text = (
        f"👋 <b>Hello, {user_name}!</b>\n\n"
        "Welcome to <b>TikSaveHD</b>.\n\n"
        "📥 <b>How to use:</b>\n"
        "Simply paste and send any TikTok video or photo link here. I will automatically fetch and send the <b>No-Watermark HD video</b> or images.\n\n"
        "⏳ <i>Note: For copyright safety, downloaded videos are automatically deleted after 10 minutes.</i>"
    )
    await message.answer(welcome_text, parse_mode=ParseMode.HTML)


@dp.message(F.web_app_data)
async def handle_webapp_data(message: Message):
    try:
        payload = json.loads(message.web_app_data.data)
        link = payload.get("url", "").strip()
        match = re.search(TIKTOK_REGEX, link)
        if match:
            await send_media_to_chat_id(message.chat.id, match.group(1))
    except Exception:
        pass


@dp.message(F.text.regexp(TIKTOK_REGEX))
async def handle_tiktok_link(message: Message):
    match = re.search(TIKTOK_REGEX, message.text)
    await send_media_to_chat_id(message.chat.id, match.group(1), reply_to_message_id=message.message_id)


# ==================== WEB SERVER & PROXY ENDPOINTS ====================

async def index_page(request):
    if os.path.exists("index.html"):
        return web.FileResponse("index.html")
    return web.Response(text="TikTok Bot is Running!")


async def api_download(request):
    link = request.query.get("link", "").strip()
    if not link:
        return web.json_response({"error": "Missing link parameter"}, status=400)
    try:
        info = await fetch_tiktok_data(link)
        return web.json_response(info)
    except Exception as e:
        return web.json_response({"error": str(e)}, status=400)


async def api_proxy_download(request):
    """Forces browser/phone/PC to download the file directly instead of opening a URL"""
    media_url = request.query.get("url", "").strip()
    filename = request.query.get("filename", "TikSaveHD_media.mp4").strip()
    if not media_url:
        return web.Response(text="Missing URL", status=400)

    try:
        async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as client:
            upstream = await client.get(media_url)
            content_type = upstream.headers.get("content-type", "application/octet-stream")
            headers = {
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Content-Type": content_type,
            }
            return web.Response(body=upstream.content, headers=headers)
    except Exception as e:
        return web.Response(text=f"Download failed: {str(e)}", status=502)


async def api_send_to_chat(request):
    """Triggers the bot to send full video/details directly to the user's Telegram chat"""
    try:
        data = await request.json()
        user_id = data.get("user_id")
        tiktok_url = data.get("url", "").strip()
        if not user_id or not tiktok_url:
            return web.json_response({"error": "Missing user_id or url"}, status=400)

        match = re.search(TIKTOK_REGEX, tiktok_url)
        clean_url = match.group(1) if match else tiktok_url

        asyncio.create_task(send_media_to_chat_id(int(user_id), clean_url))
        return web.json_response({"status": "sent"})
    except Exception as e:
        return web.json_response({"error": str(e)}, status=400)


async def api_report(request):
    try:
        payload = await request.json()
        print("USER REPORT:", payload)
        return web.json_response({"status": "ok"})
    except Exception:
        return web.json_response({"error": "Invalid report payload"}, status=400)


async def start_web_server():
    app = web.Application()
    app.router.add_get("/", index_page)
    app.router.add_get("/api/download", api_download)
    app.router.add_get("/api/proxy_download", api_proxy_download)
    app.router.add_post("/api/send_to_chat", api_send_to_chat)
    app.router.add_post("/api/report", api_report)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", 8080))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()


async def main():
    await start_web_server()
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
