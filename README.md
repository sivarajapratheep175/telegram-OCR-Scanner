# SPLANJOX OCR Scanner

Telegram bot that extracts text from images and scanned PDF documents using Tesseract OCR.

## Features

- JPG, JPEG, PNG, WebP, BMP, TIFF image support
- Multi-page scanned PDF support
- English, Tamil and Sinhala OCR
- Multiple images processed as one OCR request
- Automatic image enhancement
- Inline image/PDF scan buttons and OCR language selection
- OCR results displayed in the processing message, with TXT fallback for long text
- Plain-message copy action (Telegram bots cannot access the user's clipboard)
- TXT, Word and searchable PDF downloads
- Text translation to English, Tamil or Sinhala
- `/translate en|ta|si` command for direct text translation
- Bot command menu configured automatically at startup
- Render `/health` endpoint and a non-blocking ten-minute self-ping
- Configurable file size, PDF page limit, OCR DPI, and language

## Requirements

- Python 3.11 or newer
- Tesseract OCR installed on the host system
- A Telegram bot token from `@BotFather`
- Internet access for text translation
- Tesseract language packages `eng`, `tam`, and `sin`

## Setup

1. Install dependencies:
   ```powershell
   py -m pip install -r requirements.txt
   ```

2. Install Tesseract OCR:
   - Windows: https://github.com/UB-Mannheim/tesseract/wiki
   - Ensure the `tesseract` executable is on `PATH`, or set `TESSERACT_CMD` in `.env`.
   - Install English, Tamil and Sinhala language data.

3. Create the environment file:
   ```powershell
   Copy-Item .env.example .env
   ```

4. Put the Telegram bot token in `.env`.

5. Start the bot:
   ```powershell
   py ocr-scanner.py
   ```

## Deploy to Render

The Render native Python runtime does not include Tesseract. Deploy with the
included `Dockerfile` so the OCR engine and English, Tamil, and Sinhala
language data are installed in the running image.

1. In Render, set the service runtime to **Docker** and keep the repository
   root as the Docker build context.
2. Set `PORT` to `10000` and add `BOT_TOKEN` as a secret environment variable.
3. Optionally set `OCR_LANGUAGES` to `eng+tam+sin`. Render provides
   `RENDER_EXTERNAL_URL` automatically for the health check and self-ping.
4. Deploy the latest commit. Let the Dockerfile provide the start command.

The `.dockerignore` excludes `.env`, so the local token file is not copied into
the image.

## Configuration

- `BOT_TOKEN`: Telegram bot token (required)
- `OCR_LANGUAGES`: Tesseract language codes joined with `+`, for example `eng+tam`
- `MAX_FILE_SIZE_MB`: Maximum upload size in MB
- `MAX_PDF_PAGES`: Maximum number of PDF pages
- `PDF_DPI`: PDF rasterization resolution
- `MAX_IMAGES`: Maximum images accepted in one media batch
- `TESSERACT_CMD`: Optional full path to `tesseract.exe`
- `SELF_PING_URL`: Optional public base URL override; otherwise Render's `RENDER_EXTERNAL_URL` is used

On Render, the bot binds `0.0.0.0:10000`, serves `GET /health`, and uses
Render's `RENDER_EXTERNAL_URL` to ping that public route every ten minutes.
This can prevent inactivity spin-down while the process is running, but cannot
wake a service that has already stopped or override host limits.
