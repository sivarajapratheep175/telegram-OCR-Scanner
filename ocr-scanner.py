import os
import logging
import asyncio
import tempfile
import shutil
import uuid
from pathlib import Path

import pymupdf as fitz
import pytesseract
import httpx
from PIL import Image, ImageOps
from docx import Document
from deep_translator import GoogleTranslator
from dotenv import load_dotenv
from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)


load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
OCR_LANGUAGES = os.getenv("OCR_LANGUAGES", "eng+tam+sin")
TESSERACT_CMD = os.getenv("TESSERACT_CMD")
MAX_FILE_SIZE = int(os.getenv("MAX_FILE_SIZE_MB", "20")) * 1024 * 1024
MAX_PDF_PAGES = int(os.getenv("MAX_PDF_PAGES", "15"))
PDF_DPI = int(os.getenv("PDF_DPI", "150"))
MAX_IMAGES = int(os.getenv("MAX_IMAGES", "10"))
SELF_PING_INTERVAL_SECONDS = 10 * 60
RENDER_PORT = 10000

SUPPORTED_IMAGES = {
    ".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff", ".tif"
}

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

if TESSERACT_CMD:
    pytesseract.pytesseract.tesseract_cmd = TESSERACT_CMD


def enhance_image(image):
    image = ImageOps.exif_transpose(image).convert("RGB")
    image = ImageOps.autocontrast(ImageOps.grayscale(image))
    return image.point(lambda value: 0 if value < 180 else 255)


def extract_image_text(image_path, languages=OCR_LANGUAGES):
    with Image.open(image_path) as opened:
        image = enhance_image(opened)

    return pytesseract.image_to_string(
        image,
        lang=languages,
        config="--oem 3 --psm 6",
    ).strip()


def extract_pdf_text(pdf_path, languages=OCR_LANGUAGES):
    extracted_pages = []
    document = fitz.open(pdf_path)

    try:
        if document.page_count > MAX_PDF_PAGES:
            raise ValueError(
                f"PDF contains {document.page_count} pages. "
                f"Maximum allowed is {MAX_PDF_PAGES}."
            )

        scale = PDF_DPI / 72
        for page_number, page in enumerate(document):
            pixmap = page.get_pixmap(
                matrix=fitz.Matrix(scale, scale),
                alpha=False,
            )
            image = Image.frombytes(
                "RGB",
                [pixmap.width, pixmap.height],
                pixmap.samples,
            )
            page_text = pytesseract.image_to_string(
                enhance_image(image),
                lang=languages,
                config="--oem 3 --psm 6",
            ).strip()
            extracted_pages.append(
                f"--- Page {page_number + 1} ---\n\n{page_text}"
            )

        return "\n\n".join(extracted_pages)
    finally:
        document.close()


def create_docx(text, output_path):
    document = Document()
    document.add_heading("SPLANJOX OCR Result", level=1)
    for block in text.replace("\r\n", "\n").split("\n"):
        if block:
            document.add_paragraph(block)
    document.save(output_path)


def create_searchable_pdf(
    source_path,
    text,
    output_path,
    languages=OCR_LANGUAGES,
):
    if source_path.suffix.lower() == ".pdf":
        source = fitz.open(source_path)
        scale = PDF_DPI / 72

        for page in source:
            pixmap = page.get_pixmap(
                matrix=fitz.Matrix(scale, scale),
                alpha=False,
            )
            image = Image.frombytes(
                "RGB",
                [pixmap.width, pixmap.height],
                pixmap.samples,
            )
            data = pytesseract.image_to_data(
                enhance_image(image),
                lang=languages,
                config="--oem 3 --psm 6",
                output_type=pytesseract.Output.DICT,
            )

            x_scale = page.rect.width / pixmap.width
            y_scale = page.rect.height / pixmap.height
            for word, left, top, width, height, confidence in zip(
                data["text"],
                data["left"],
                data["top"],
                data["width"],
                data["height"],
                data["conf"],
            ):
                if not word or int(confidence) < 20:
                    continue
                rect = fitz.Rect(
                    left * x_scale,
                    top * y_scale,
                    (left + width) * x_scale,
                    (top + height) * y_scale,
                )
                fontsize = max(1, rect.height * 0.75)
                page.insert_textbox(
                    rect,
                    word,
                    fontsize=fontsize,
                    fontname="helv",
                    render_mode=3,
                    overlay=True,
                )

        source.save(output_path)
        source.close()
        return

    with Image.open(source_path) as opened:
        image = enhance_image(opened)
        width, height = image.size

    pdf = fitz.open()
    page = pdf.new_page(width=max(72, width), height=max(72, height))
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as temp_image:
        temp_path = temp_image.name
    image.save(temp_path)
    page.insert_image(page.rect, filename=temp_path)

    data = pytesseract.image_to_data(
        image,
        lang=languages,
        config="--oem 3 --psm 6",
        output_type=pytesseract.Output.DICT,
    )
    x_scale = page.rect.width / width
    y_scale = page.rect.height / height
    for word, left, top, box_width, box_height, confidence in zip(
        data["text"],
        data["left"],
        data["top"],
        data["width"],
        data["height"],
        data["conf"],
    ):
        if word and int(confidence) >= 20:
            rect = fitz.Rect(
                left * x_scale,
                top * y_scale,
                (left + box_width) * x_scale,
                (top + box_height) * y_scale,
            )
            page.insert_textbox(
                rect,
                word,
                fontsize=max(1, rect.height * 0.75),
                render_mode=3,
                overlay=True,
            )

    pdf.save(output_path)
    pdf.close()
    Path(temp_path).unlink(missing_ok=True)


def result_keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("📋 Copy", callback_data="copy_result"),
            InlineKeyboardButton("📄 Get TXT", callback_data="download_txt"),
        ],
        [
            InlineKeyboardButton("🌐 Translate", callback_data="translate"),
            InlineKeyboardButton("🔁 Rescan", callback_data="rescan"),
        ],
        [
            InlineKeyboardButton("📝 Word", callback_data="download_docx"),
            InlineKeyboardButton("🔎 Searchable PDF", callback_data="download_pdf"),
        ],
    ])


def main_keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("📸 Scan Image", callback_data="scan_image"),
            InlineKeyboardButton("📄 Scan PDF", callback_data="scan_pdf"),
        ],
        [
            InlineKeyboardButton("🌐 Language", callback_data="language"),
            InlineKeyboardButton("❓ Help", callback_data="help"),
        ],
    ])


def language_keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("Auto", callback_data="language_auto"),
            InlineKeyboardButton("English", callback_data="language_eng"),
        ],
        [
            InlineKeyboardButton("தமிழ்", callback_data="language_tam"),
            InlineKeyboardButton("සිංහල", callback_data="language_sin"),
        ],
    ])


def translation_keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("English", callback_data="translate_en"),
            InlineKeyboardButton("தமிழ்", callback_data="translate_ta"),
            InlineKeyboardButton("සිංහල", callback_data="translate_si"),
        ],
    ])


def store_result(context, chat_id, text, source_path=None, languages=OCR_LANGUAGES):
    persistent_source = None
    if source_path:
        source_dir = Path(tempfile.gettempdir()) / f"splanjax_{chat_id}_{uuid.uuid4().hex}"
        source_dir.mkdir(parents=True, exist_ok=True)
        persistent_source = source_dir / source_path.name
        shutil.copy2(source_path, persistent_source)

    context.bot_data.setdefault("ocr_results", {})[chat_id] = {
        "text": text,
        "source": str(persistent_source) if persistent_source else None,
        "languages": languages,
    }


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "👋 Welcome to OCR Scanner X\n\n"
        "Send me a photo, screenshot or PDF and I'll extract the text for you.\n\n"
        "🌐 Supports: English • தமிழ் • සිංහල",
        reply_markup=main_keyboard(),
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "📖 SPLANJOX OCR Scanner\n\n"
        "Send a photo, screenshot or PDF to extract its text. "
        "You can send multiple images together.\n\n"
        "Choose a language with /language. Results can be copied, "
        "translated or downloaded as TXT, Word or searchable PDF.\n\n"
        "Commands:\n"
        "/start - Start the bot\n"
        "/language - Choose OCR language\n"
        "/help - Show instructions\n"
        "/about - About this bot\n"
        "/status - Check OCR engine status\n"
        "/translate en|ta|si - Translate a custom text message\n\n"
        f"Maximum file size: {MAX_FILE_SIZE // (1024 * 1024)} MB\n"
        f"Maximum PDF pages: {MAX_PDF_PAGES}\n"
        f"Maximum batch images: {MAX_IMAGES}"
    )


async def language_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Choose the language used for OCR. Auto uses English, Tamil and Sinhala.",
        reply_markup=language_keyboard(),
    )


async def about_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "OCR Scanner X extracts text from images and scanned PDFs, "
        "with English, Tamil and Sinhala OCR."
    )


async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tesseract_path = shutil.which("tesseract") or TESSERACT_CMD
    languages = context.user_data.get("ocr_languages", OCR_LANGUAGES)
    if tesseract_path:
        status = f"✅ Tesseract available\n`{tesseract_path}`"
    else:
        status = "❌ Tesseract not found"

    await update.message.reply_text(
        "⚙️ SPLANJOX OCR Scanner Status\n\n"
        f"{status}\n"
        f"🌐 Languages: `{languages}`\n"
        f"📦 Max file size: {MAX_FILE_SIZE // (1024 * 1024)} MB",
        parse_mode="Markdown",
    )


async def process_files(update, context, files):
    message = update.message
    status = await message.reply_text("⏳ Scanning your file...")
    languages = context.user_data.get("ocr_languages", OCR_LANGUAGES)

    try:
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_dir = Path(temp_dir)
            texts = []
            first_source = None

            for index, item in enumerate(files):
                telegram_file = item["telegram_file"]
                filename = item["filename"]
                if telegram_file.file_size and telegram_file.file_size > MAX_FILE_SIZE:
                    await status.edit_text(
                        f"❌ {filename} exceeds "
                        f"{MAX_FILE_SIZE // (1024 * 1024)} MB."
                    )
                    return

                input_path = temp_dir / f"{index}_{filename}"
                await telegram_file.download_to_drive(custom_path=input_path)
                first_source = first_source or input_path

                extension = input_path.suffix.lower()
                if extension == ".pdf":
                    text = await asyncio.to_thread(
                        extract_pdf_text,
                        input_path,
                        languages,
                    )
                elif extension in SUPPORTED_IMAGES:
                    text = await asyncio.to_thread(
                        extract_image_text,
                        input_path,
                        languages,
                    )
                else:
                    await status.edit_text(
                        "⚠️ That file type isn't supported.\n"
                        "Please send a JPG, PNG or PDF."
                    )
                    return

                if text:
                    texts.append(
                        f"--- Image/PDF {index + 1} ---\n\n{text}"
                        if len(files) > 1
                        else text
                    )

            extracted_text = "\n\n".join(texts).strip()
            if not extracted_text:
                await status.edit_text(
                    "⚠️ I couldn't find any text in that image.\n"
                    "Try a clearer, well-lit photo with the text facing straight on."
                )
                return

            chat_id = message.chat_id
            store_result(
                context,
                chat_id,
                extracted_text,
                first_source,
                languages,
            )

            result_message = f"✅ Text extracted\n\n{extracted_text}"
            if len(result_message) <= 4096:
                await status.edit_text(
                    result_message,
                    reply_markup=result_keyboard(),
                )
            else:
                await status.edit_text(
                    "✅ Text extracted. It's longer than Telegram's message "
                    "limit, so I've attached it as a TXT file.",
                    reply_markup=result_keyboard(),
                )
                output_path = temp_dir / "SPLANJOX_OCR_Result.txt"
                output_path.write_text(extracted_text, encoding="utf-8")
                with output_path.open("rb") as output_file:
                    await message.reply_document(
                        document=output_file,
                        filename=output_path.name,
                        caption="📄 Extracted text",
                    )
    except ValueError as error:
        await status.edit_text(f"⚠️ {error}")
    except pytesseract.TesseractNotFoundError:
        logger.exception("Tesseract executable not found")
        await status.edit_text(
            "⚠️ OCR engine not found. Please contact the bot administrator."
        )
    except pytesseract.TesseractError:
        logger.exception("Tesseract OCR error")
        await status.edit_text(
            "⚠️ OCR failed. Please try another file or contact the bot administrator."
        )
    except Exception:
        logger.exception("File processing failed")
        await status.edit_text(
            "❌ Something went wrong while processing the file."
        )


async def handle_file(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    chat_id = message.chat_id
    requested_mode = context.user_data.get("scan_mode")

    if message.photo:
        if requested_mode == "pdf":
            await message.reply_text("Please send a PDF document for PDF scanning.")
            return
        telegram_file = await message.photo[-1].get_file()
        filename = "uploaded_image.jpg"
        item = {"telegram_file": telegram_file, "filename": filename}
    elif message.document:
        document = message.document
        filename = Path(document.file_name or "uploaded_file").name
        extension = Path(filename).suffix.lower()
        is_image = extension in SUPPORTED_IMAGES or (
            document.mime_type and document.mime_type.startswith("image/")
        )
        is_pdf = extension == ".pdf" or document.mime_type == "application/pdf"
        if not (is_image or is_pdf):
            await message.reply_text(
                "⚠️ That file type isn't supported.\n"
                "Please send a JPG, PNG or PDF."
            )
            return
        if requested_mode == "image" and not is_image:
            await message.reply_text(
                "Please send a JPG, PNG or other supported image."
            )
            return
        if requested_mode == "pdf" and not is_pdf:
            await message.reply_text("Please send a PDF document.")
            return

        telegram_file = await document.get_file()
        item = {"telegram_file": telegram_file, "filename": filename}
    else:
        return

    context.user_data.pop("scan_mode", None)
    media_group_id = message.media_group_id
    if media_group_id:
        buffer_key = f"{chat_id}:{media_group_id}"
        buffer = context.application.bot_data.setdefault("media_buffers", {})
        batch = buffer.setdefault(buffer_key, [])
        batch.append(item)

        if len(batch) > MAX_IMAGES:
            batch.pop()
            await message.reply_text(
                f"❌ Maximum batch size is {MAX_IMAGES} images."
            )
            return

        if len(batch) == 1:
            async def process_later():
                await asyncio.sleep(1.5)
                latest = buffer.pop(buffer_key, [])
                if latest:
                    await process_files(update, context, latest)

            asyncio.create_task(process_later())
    else:
        await process_files(update, context, [item])


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    chat_id = query.message.chat_id
    action = query.data

    if action in {"scan_image", "scan_pdf"}:
        context.user_data["scan_mode"] = (
            "image" if action == "scan_image" else "pdf"
        )
        prompt = (
            "📸 Send a photo or supported image."
            if action == "scan_image"
            else "📄 Send a PDF document."
        )
        await query.edit_message_text(prompt)
        return

    if action == "language":
        await query.edit_message_text(
            "Choose the language used for OCR. Auto uses English, Tamil and Sinhala.",
            reply_markup=language_keyboard(),
        )
        return

    language_options = {
        "language_auto": ("Auto (English, Tamil and Sinhala)", OCR_LANGUAGES),
        "language_eng": ("English", "eng"),
        "language_tam": ("Tamil", "tam"),
        "language_sin": ("Sinhala", "sin"),
    }
    if action in language_options:
        label, languages = language_options[action]
        context.user_data["ocr_languages"] = languages
        await query.edit_message_text(f"✅ OCR language set to {label}.")
        return

    if action == "help":
        await query.edit_message_text(
            "Send a photo, screenshot or PDF to extract its text. "
            "You can send multiple images together.\n\n"
            "Use /language to choose the OCR language. Results can be copied, "
            "translated or downloaded as TXT, Word or searchable PDF."
        )
        return

    if action == "rescan":
        context.user_data.pop("scan_mode", None)
        await query.message.reply_text(
            "Send another photo, image or PDF to scan."
        )
        return

    if action == "translate":
        await query.message.reply_text(
            "Choose a language to translate the extracted text into.",
            reply_markup=translation_keyboard(),
        )
        return

    data = context.bot_data.setdefault("ocr_results", {}).get(chat_id)
    if not data:
        await query.message.reply_text("No OCR result is available yet.")
        return

    text = data["text"]
    source = Path(data["source"]) if data["source"] else None

    if action in {"copy_result", "preview"}:
        if len(text) <= 4096:
            await query.message.reply_text(text)
        else:
            with tempfile.TemporaryDirectory() as temp_dir:
                output = Path(temp_dir) / "SPLANJOX_OCR_Result.txt"
                output.write_text(text, encoding="utf-8")
                with output.open("rb") as output_file:
                    await query.message.reply_document(
                        document=output_file,
                        filename=output.name,
                        caption="📄 Text is too long to send as a message.",
                    )
        return

    if action.startswith("translate_"):
        targets = {"translate_en": "en", "translate_ta": "ta", "translate_si": "si"}
        if action not in targets:
            return
        target = targets[action]
        try:
            translated = await asyncio.to_thread(
                GoogleTranslator(source="auto", target=target).translate,
                text[:4900],
            )
            result = f"🌐 Translated text ({target}):\n\n{translated}"
            if len(result) <= 4096:
                await query.message.reply_text(result)
            else:
                await query.message.reply_text(
                    "🌐 Translation is too long for a message; sending it as a TXT file."
                )
                with tempfile.TemporaryDirectory() as temp_dir:
                    output = Path(temp_dir) / "SPLANJOX_Translation.txt"
                    output.write_text(translated, encoding="utf-8")
                    with output.open("rb") as output_file:
                        await query.message.reply_document(
                            document=output_file,
                            filename=output.name,
                        )
        except Exception:
            logger.exception("Translation failed")
            await query.message.reply_text(
                "❌ Translation failed. Check internet access and try again."
            )
        return

    with tempfile.TemporaryDirectory() as temp_dir:
        temp_dir = Path(temp_dir)

        if action == "download_txt":
            output = temp_dir / "SPLANJOX_OCR_Result.txt"
            output.write_text(text, encoding="utf-8")
            filename = output.name
        elif action == "download_docx":
            output = temp_dir / "SPLANJOX_OCR_Result.docx"
            await asyncio.to_thread(create_docx, text, output)
            filename = output.name
        elif action == "download_pdf":
            output = temp_dir / "SPLANJOX_Searchable_Result.pdf"
            if source and source.exists():
                await asyncio.to_thread(
                    create_searchable_pdf,
                    source,
                    text,
                    output,
                    data.get("languages", OCR_LANGUAGES),
                )
            else:
                await query.message.reply_text(
                    "❌ The original file is no longer available."
                )
                return
            filename = output.name
        else:
            return

        with output.open("rb") as output_file:
            await query.message.reply_document(
                document=output_file,
                filename=filename,
                caption="📄 SPLANJOX OCR Result",
            )


async def translate_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text(
            "Usage: `/translate en|ta|si Your text here`",
            parse_mode="Markdown",
        )
        return

    target = context.args[0].lower()
    if target not in {"en", "ta", "si"}:
        await update.message.reply_text("Supported targets: en, ta, si")
        return

    source_text = " ".join(context.args[1:])
    if not source_text:
        await update.message.reply_text("Please include text after the language code.")
        return

    try:
        translated = await asyncio.to_thread(
            GoogleTranslator(source="auto", target=target).translate,
            source_text,
        )
        await update.message.reply_text(
            f"🌐 Translated text ({target}):\n\n{translated}"
        )
    except Exception:
        logger.exception("Custom translation failed")
        await update.message.reply_text(
            "❌ Translation failed. Check internet access and try again."
        )


async def text_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Send an image or PDF, or use /help for instructions."
    )


async def health_endpoint(reader, writer):
    try:
        request_line = await asyncio.wait_for(reader.readline(), timeout=3)
        parts = request_line.decode("ascii", "ignore").split()
        path = parts[1].split("?", 1)[0] if len(parts) >= 2 else ""
        status = "200 OK" if path == "/health" else "404 Not Found"
        body = b"ok\n" if path == "/health" else b"not found\n"
        response = (
            f"HTTP/1.1 {status}\r\n"
            "Content-Type: text/plain; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii") + body
        writer.write(response)
        await writer.drain()
    except (asyncio.TimeoutError, ConnectionError):
        logger.debug("Health endpoint client disconnected or timed out")
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except ConnectionError:
            logger.debug("Health endpoint connection closed")


async def self_ping_loop(url):
    async with httpx.AsyncClient(timeout=10) as client:
        while True:
            await asyncio.sleep(SELF_PING_INTERVAL_SECONDS)
            try:
                response = await client.get(url)
                response.raise_for_status()
                logger.info("Self-ping succeeded: %s", url)
            except httpx.HTTPError:
                logger.warning("Self-ping failed: %s", url, exc_info=True)


async def post_init(application):
    await application.bot.set_my_commands([
        BotCommand("start", "Start the bot"),
        BotCommand("language", "Choose OCR language"),
        BotCommand("help", "How to use"),
        BotCommand("about", "About this bot"),
        BotCommand("status", "Check OCR engine status"),
        BotCommand("translate", "Translate text"),
    ])

    if not os.getenv("PORT") and not os.getenv("RENDER_EXTERNAL_URL"):
        logger.info("PORT is not set; Render health endpoint is disabled")
        return

    server = await asyncio.start_server(
        health_endpoint,
        host="0.0.0.0",
        port=RENDER_PORT,
    )
    application.bot_data["health_server"] = server
    logger.info("Health endpoint listening on port %s at /health", RENDER_PORT)

    external_url = os.getenv("SELF_PING_URL") or os.getenv("RENDER_EXTERNAL_URL")
    if external_url:
        ping_url = f"{external_url.rstrip('/')}/health"
        application.bot_data["self_ping_task"] = asyncio.create_task(
            self_ping_loop(ping_url),
            name="self-ping",
        )
        logger.info(
            "Self-ping scheduled every %s seconds",
            SELF_PING_INTERVAL_SECONDS,
        )
    else:
        logger.warning(
            "Self-ping is disabled: set SELF_PING_URL or use Render's "
            "RENDER_EXTERNAL_URL."
        )


async def post_shutdown(application):
    ping_task = application.bot_data.get("self_ping_task")
    if ping_task:
        ping_task.cancel()
        try:
            await ping_task
        except asyncio.CancelledError:
            pass

    server = application.bot_data.get("health_server")
    if server:
        server.close()
        await server.wait_closed()


def main():
    if not BOT_TOKEN:
        raise ValueError("BOT_TOKEN is missing. Configure your .env file.")

    application = (
        ApplicationBuilder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )
    application.bot_data.setdefault("media_buffers", {})
    application.bot_data.setdefault("ocr_results", {})

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("language", language_command))
    application.add_handler(CommandHandler("about", about_command))
    application.add_handler(CommandHandler("status", status_command))
    application.add_handler(CommandHandler("translate", translate_command))
    application.add_handler(CallbackQueryHandler(handle_callback))
    application.add_handler(
        MessageHandler(
            filters.PHOTO | filters.Document.ALL,
            handle_file,
        )
    )
    application.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, text_message)
    )

    tesseract_path = shutil.which("tesseract") or TESSERACT_CMD
    if not tesseract_path:
        logger.warning(
            "Tesseract was not found. Set TESSERACT_CMD in .env "
            "if it is installed outside PATH."
        )

    logger.info("SPLANJOX OCR Scanner is running...")
    application.run_polling()


if __name__ == "__main__":
    main()
