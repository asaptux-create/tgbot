import yt_dlp
from aiogram import Bot, Dispatcher, types
from aiogram.filters import Command
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, BufferedInputFile
import asyncio
import os
import re
import requests
import logging
import tempfile
import time

# -------------------- Новое: проверка ссылок --------------------
# Регулярное выражение для проверки YouTube ссылок
YOUTUBE_REGEX = r'(https?://)?(www\.)?(youtube\.com|youtu\.be)/.+'

# -------------------- Настройки --------------------
TOKEN = "8082864335:AAGiK8ywanBoxs4NFtRZevlAhrwqHG5UnjE"
FFMPEG_PATH = r"C:\ffmpeg-2025-09-22-git-c9168717bf-full_build\ffmpeg-2025-09-22-git-c9168717bf-full_build\bin"

# создаём временную папку для кэша (ОС сама её почистит при перезапуске)
CACHE_DIR = tempfile.mkdtemp(prefix="yt_audio_")

# -------------------- Авто-чистка кэша --------------------
def clean_old_files(folder: str, max_age_sec: int = 3600) -> None:
    """Удаляет файлы в папке, которым больше max_age_sec секунд"""
    now = time.time()
    for f in os.listdir(folder):
        path = os.path.join(folder, f)
        if os.path.isfile(path) and now - os.path.getmtime(path) > max_age_sec:
            try:
                os.remove(path)
            except Exception:
                pass

async def auto_clean_cache() -> None:
    """Фоновая задача — каждые 30 минут чистит старые файлы"""
    while True:
        clean_old_files(CACHE_DIR, max_age_sec=3600)  # удаляем старше 1 часа
        await asyncio.sleep(1800)  # повторяем каждые 30 минут

bot = Bot(token=TOKEN)
dp = Dispatcher()
user_links: dict[int, str] = {}
user_videos: dict[int, dict] = {}
user_info_msgs: dict[int, types.Message] = {}
started_users: set[int] = set()

# -------------------- Логирование --------------------
logging.basicConfig(filename="download_errors.log", level=logging.ERROR)

# -------------------- Вспомогательные функции --------------------
def clean_filename(name: str) -> str:
    return re.sub(r'[\/*?:"<>|]', "", name)

def estimate_size(duration_sec: int, bitrate_kbps: int) -> float:
    return round((duration_sec * bitrate_kbps * 1000) / 8 / 1024 / 1024, 1)

def quality_keyboard() -> InlineKeyboardMarkup:
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="MP3", callback_data="format_mp3"),
            InlineKeyboardButton(text="M4A", callback_data="format_m4a"),
            InlineKeyboardButton(text="WAV", callback_data="format_wav"),
            InlineKeyboardButton(text="FLAC", callback_data="format_flac"),
        ]
    ])
    return keyboard

async def progress_hook(d: dict) -> None:
    if d['status'] == 'downloading':
        percent = d.get('_percent_str', '0%')
        speed = d.get('_speed_str', '0B/s')
        eta = d.get('_eta_str', '?')
        chat_message = d.get('chat_message')
        if chat_message:
            try:
                await chat_message.edit_text(f"cкачивание: {percent} | 🚀 {speed} | ⏳ Осталось: {eta}")
            except Exception:
                pass

# -------------------- Обработчики команд ---------------------
@dp.message(Command("start"))
async def start_command(message: types.Message) -> None:
    user_id = message.from_user.id
    started_users.add(user_id)
    await message.answer("HELLO! отправь ссылку на youtube, и получишь чистое аудио 🎵")

@dp.message(Command("restart"))
async def restart_command(message: types.Message) -> None:
    await message.answer("бот перезапущен! отправь ссылку на youtube для скачивания аудио.")

@dp.message(Command("about"))
async def about_command(message: types.Message) -> None:
    await message.answer(
        "этот бот конвертирует видео с youtube в аудио.\n"
        "создан для удобства скачивания музыки и подкастов.\n"
        "создатель: jillzaay"
    )

@dp.message()
async def download_audio(message: types.Message) -> None:
    text = message.text.strip()

    if text.startswith("/"):
        return

    # Проверяем, похоже ли это на ссылку (любой формат)
    is_link = bool(re.match(r'https?://', text))

    # Если похоже на ссылку, но не подходит под YouTube
    if is_link and not re.match(YOUTUBE_REGEX, text):
        await message.answer("⚠️ ошибка! отправь правильную ссылку на youtube.")
        return

    # Если не похоже на ссылку — просто текст
    if not is_link:
        await message.answer(
            "я не умею работать с текстом 😅\n"
            "отправь мне ссылку на youtube, чтобы я мог скачать аудио."
        )
        return

    # ------------------ Удаляем сообщение пользователя ------------------
    await message.delete()
    user_links[message.from_user.id] = text

    # ------------------ Сразу показываем "готовим инфо..." ------------------
    info_msg = await message.answer("🔄 подготавливаю информацию о видео...")

    ydl_opts = {
        'format': 'bestaudio/best',
        'ffmpeg_location': FFMPEG_PATH,
        'outtmpl': os.path.join(CACHE_DIR, '%(uploader)s - %(title)s.%(ext)s'),
        'writethumbnail': True,
        'socket_timeout': 600,
        'retries': 10,
        'fragment_retries': 10
    }

    try:
        # Получаем информацию о видео
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(text, download=False)

        user_videos[message.from_user.id] = info
        duration = info.get('duration', 0)
        title = info.get('title')
        uploader = info.get('uploader')
        thumbnail = info.get('thumbnail')

        sizes_text = (
            f"MP3   — {estimate_size(duration, 192)} MB\n"
            f"M4A   — {estimate_size(duration, 256)} MB\n"
            f"WAV   — {estimate_size(duration, 1411)} MB\n"
            f"FLAC  — {estimate_size(duration, 1000)} MB"
        )

        caption_text = f"{title}\n{uploader}\n\n{sizes_text}\nформаты для скачивания:"

        # ------------------ Обновляем сообщение с инфо ------------------
        if thumbnail:
            await info_msg.edit_media(
                types.InputMediaPhoto(media=thumbnail, caption=caption_text),
                reply_markup=quality_keyboard()
            )
        else:
            await info_msg.edit_text(caption_text, reply_markup=quality_keyboard())

        user_info_msgs[message.from_user.id] = info_msg

    except Exception as e:
        logging.error(f"ошибка при получении информации {text}: {e}")
        await info_msg.edit_text(f"❌ ошибка при получении информации: {e}")

        if thumbnail:
            info_msg = await message.answer_photo(
                thumbnail,
                caption=caption_text,
                parse_mode="Markdown",
                reply_markup=quality_keyboard()
            )
        else:
            info_msg = await message.answer(
                caption_text,
                parse_mode="Markdown",
                reply_markup=quality_keyboard()
            )

        user_info_msgs[message.from_user.id] = info_msg

    except Exception as e:
        logging.error(f"ошибка при получении информации {text}: {e}")
        await message.answer(f"ошибка при получении информации: {e}")

@dp.callback_query()
async def handle_quality(call: types.CallbackQuery) -> None:
    user_id = call.from_user.id
    if user_id not in user_links or user_id not in user_videos:
        await call.message.answer("сначала отправь ссылку на youtube!")
        return

    format_choice = call.data.split("_")[1]
    url = user_links.pop(user_id)
    info = user_videos.pop(user_id)
    info_msg = await call.message.answer(f"скачиваю аудио в {format_choice.upper()}... ⏳")

    postprocessors = []
    if format_choice.lower() == "mp3":
        postprocessors = [{'key': 'FFmpegExtractAudio', 'preferredcodec': 'mp3', 'preferredquality': '192'},
                          {'key': 'EmbedThumbnail'}, {'key': 'FFmpegMetadata', 'add_metadata': True}]
    elif format_choice.lower() == "m4a":
        postprocessors = [{'key': 'FFmpegExtractAudio', 'preferredcodec': 'm4a'},
                          {'key': 'EmbedThumbnail'}, {'key': 'FFmpegMetadata', 'add_metadata': True}]
    elif format_choice.lower() == "wav":
        postprocessors = [{'key': 'FFmpegExtractAudio', 'preferredcodec': 'wav'},
                          {'key': 'FFmpegMetadata', 'add_metadata': True}]
    elif format_choice.lower() == "flac":
        postprocessors = [{'key': 'FFmpegExtractAudio', 'preferredcodec': 'flac'},
                          {'key': 'FFmpegMetadata', 'add_metadata': True}]

    ydl_opts = {
        'format': 'bestaudio/best',
        'ffmpeg_location': FFMPEG_PATH,
        'outtmpl': os.path.join(CACHE_DIR, '%(uploader)s - %(title)s.%(ext)s'),
        'postprocessors': postprocessors,
        'writethumbnail': True,
        'socket_timeout': 600,
        'retries': 10,
        'fragment_retries': 10,
        'progress_hooks': [
            lambda d: asyncio.create_task(progress_hook({**d, 'chat_message': info_msg}))
        ]
    }

    try:
        for attempt in range(3):
            try:
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    ydl.download([url])
                    break
            except Exception as e:
                logging.error(f"попытка {attempt + 1} не удалась: {e}")
                if attempt == 2:
                    raise e

        downloaded_file = ydl.prepare_filename(info)
        base, _ = os.path.splitext(downloaded_file)
        safe_name = clean_filename(
            f"{info.get('uploader', 'Unknown')} - {info.get('title', 'Unknown')}.{format_choice}")
        possible_files = [base + f".{format_choice}", base + ".m4a", downloaded_file]
        real_file = next((f for f in possible_files if os.path.exists(f)), None)

        if not real_file:
            await call.message.answer("файл не найден после скачивания ❌")
            return

        # Проверяем реальный размер файла перед отправкой
        if os.path.getsize(real_file) > 50 * 1024 * 1024:  # 50 МБ
            await call.message.answer(
                "⚠️ файл слишком большой для отправки в telegram (>50MB).\n"
                "попробуй другой формат или видео поменьше."
            )
            # Чистим временные файлы
            for f in [base + ".webm", base + ".m4a", base + ".webp", base + ".jpg", real_file]:
                if os.path.exists(f):
                    try:
                        os.remove(f)
                    except Exception:
                        pass
            return

        with open(real_file, "rb") as f:
            file_bytes = f.read()
        file_to_send = BufferedInputFile(file_bytes, filename=safe_name)

        if format_choice.lower() in ["mp3", "m4a"]:
            thumb_file = None
            if info.get("thumbnail"):
                try:
                    thumb_data = requests.get(info["thumbnail"], timeout=30).content
                    thumb_file = BufferedInputFile(thumb_data, filename="cover.jpg")
                except Exception:
                    pass
            await call.message.answer_audio(
                file_to_send,
                title=info.get("title", "Unknown"),
                performer=info.get("uploader", "Unknown"),
                thumbnail=thumb_file,
                caption="@audiolinksavebot"
            )
        else:
            await call.message.answer_document(
                file_to_send,
                caption="@audiolinksavebot"
            )

        for f in [base + ".webm", base + ".m4a", base + ".webp", base + ".jpg", real_file]:
            if os.path.exists(f):
                try:
                    os.remove(f)
                except Exception:
                    pass

        info_msg_with_buttons = user_info_msgs.pop(user_id, None)
        if info_msg_with_buttons:
            try:
                await info_msg_with_buttons.delete()
            except Exception:
                pass

    except Exception as e:
        logging.error(f"ошибка при скачивании {url}: {e}")
        await call.message.answer(f"ошибка при скачивании: {e}")
    finally:
        try:
            await info_msg.delete()
        except Exception:
            pass

# -------------------- Точка входа --------------------
async def main() -> None:
    asyncio.create_task(auto_clean_cache())  # включаем авто-чистку
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())

