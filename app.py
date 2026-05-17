import os
import re
import time
import json
import subprocess
import sys
import requests
import threading
import tempfile
from flask import Flask, render_template, request, jsonify, Response, stream_with_context

# ---------- CONFIGURATION ----------
TOKEN = "8638157830:AAG-Q49T_P308ox6yj-wafe_-fg3fzS12dU"   # Replace with your bot token
BASE_URL = f"https://api.telegram.org/bot{TOKEN}"

# Set to False to skip quality selection for YouTube (instant download, like TikTok)
YT_QUALITY_SELECTION = True

COOKIES_FILE = "cookies.txt"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
RATE_LIMIT_SLEEP = 5

YOUTUBE_QUALITIES = {
    "Audio": "bestaudio",
    "144p": "best[height<=144]",
    "240p": "best[height<=240]",
    "360p": "best[height<=360]",
    "480p": "best[height<=480]",
    "720p": "best[height<=720]",
    "1080p": "best[height<=1080]",
    "1440p": "best[height<=1440]",
    "2160p": "best[height<=2160]",
}

user_sessions = {}

# ---------- CONCURRENCY CONTROL ----------
MAX_CONCURRENT_DOWNLOADS = 2
download_semaphore = threading.Semaphore(MAX_CONCURRENT_DOWNLOADS)

# ---------- YT-DLP HELPER ----------
def run_ytdlp(cmd_args, url):
    cmd = [sys.executable, "-m", "yt_dlp", "--js-runtimes", "node"] + cmd_args
    if COOKIES_FILE and os.path.exists(COOKIES_FILE):
        cmd += ["--cookies", COOKIES_FILE]
    cmd += ["--user-agent", USER_AGENT]
    cmd.append(url)
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise Exception(f"yt-dlp error: {result.stderr}")
    time.sleep(RATE_LIMIT_SLEEP)
    return result.stdout.strip()

# ---------- URL CLEANING ----------
def clean_youtube_url(url):
    url = re.sub(r'[?&]si=[^&]+', '', url)
    url = re.sub(r'[?&]pp=[^&]+', '', url)
    return url

# ---------- YOUTUBE HELPERS ----------
def get_youtube_title(url):
    return run_ytdlp(["--get-title"], url)

def get_youtube_direct_url(url, quality):
    fmt = YOUTUBE_QUALITIES.get(quality, "best")
    try:
        output = run_ytdlp(["-g", "-f", fmt], url)
        return output.split('\n')[0]
    except Exception as e:
        print(f"[WARN] Could not get direct URL for quality {quality} ({e}), using default best")
        output = run_ytdlp(["-g"], url)
        return output.split('\n')[0]

def get_youtube_thumbnail(url):
    try:
        output = run_ytdlp(["--get-thumbnail"], url)
        return output.split('\n')[0] if output else None
    except:
        return None

# ---------- TIKTOK HELPERS ----------
def get_tiktok_direct_url(url):
    api_url = "https://tikwm.com/api/"
    try:
        resp = requests.post(api_url, params={"url": url, "hd": 1}, timeout=10)
        data = resp.json()
        if data.get("code") == 0 and data.get("data", {}).get("play"):
            return data["data"]["play"]
    except:
        pass
    output = run_ytdlp(["-g"], url)
    return output.split('\n')[0]

# ---------- INSTAGRAM HELPERS ----------
def get_instagram_direct_url(url):
    output = run_ytdlp(["-g"], url)
    return output.split('\n')[0]

def get_instagram_thumbnail(url):
    try:
        output = run_ytdlp(["--get-thumbnail"], url)
        return output.split('\n')[0] if output else None
    except:
        return None

# ---------- PLATFORM DETECTION ----------
def detect_platform(url):
    if re.search(r"(tiktok\.com|vm\.tiktok\.com)", url):
        return "tiktok"
    elif re.search(r"(youtube\.com|youtu\.be)", url):
        return "youtube"
    elif re.search(r"(instagram\.com|instagr\.am)", url):
        return "instagram"
    return None

# ---------- HELPER: DOWNLOAD VIDEO TO FILE (for Telegram) ----------
def download_to_file(url, platform, quality="best"):
    fd, temp_path = tempfile.mkstemp(suffix='.mp4')
    os.close(fd)

    try:
        print(f"[DOWNLOAD] Starting download for {platform} to {temp_path}")

        if platform == 'tiktok':
            direct_url = get_tiktok_direct_url(url)
            print(f"[DOWNLOAD] Using direct TikTok URL: {direct_url}")
            resp = requests.get(direct_url, stream=True, timeout=30)
            resp.raise_for_status()
            with open(temp_path, 'wb') as f:
                for chunk in resp.iter_content(chunk_size=8192):
                    f.write(chunk)
            if os.path.getsize(temp_path) == 0:
                raise Exception("Downloaded file is empty")
            return temp_path

        elif platform == 'instagram':
            direct_url = get_instagram_direct_url(url)
            print(f"[DOWNLOAD] Using Instagram direct URL: {direct_url}")
            resp = requests.get(direct_url, stream=True, timeout=30)
            resp.raise_for_status()
            with open(temp_path, 'wb') as f:
                for chunk in resp.iter_content(chunk_size=8192):
                    f.write(chunk)
            if os.path.getsize(temp_path) == 0:
                raise Exception("Downloaded file is empty")
            return temp_path

        elif platform == 'youtube':
            fmt = YOUTUBE_QUALITIES.get(quality, "best")
            # Try direct URL first
            try:
                direct_url = get_youtube_direct_url(url, quality)
                print(f"[DOWNLOAD] Using direct URL (quality={quality}): {direct_url}")
                resp = requests.get(direct_url, stream=True, timeout=30)
                resp.raise_for_status()
                with open(temp_path, 'wb') as f:
                    for chunk in resp.iter_content(chunk_size=8192):
                        f.write(chunk)
                if os.path.getsize(temp_path) == 0:
                    raise Exception("Empty file")
                return temp_path
            except Exception as e:
                print(f"[DOWNLOAD] Direct URL failed ({e}), falling back to yt-dlp streaming...")

            # Fallback streaming subprocess
            cmd = [sys.executable, "-m", "yt_dlp", "--js-runtimes", "node", "-f", fmt, "-o", "-"]
            if COOKIES_FILE and os.path.exists(COOKIES_FILE):
                cmd += ["--cookies", COOKIES_FILE]
            cmd += ["--user-agent", USER_AGENT]
            cmd.append(url)

            print(f"[DOWNLOAD] Running: {' '.join(cmd)}")
            process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            with open(temp_path, 'wb') as f:
                while True:
                    chunk = process.stdout.read(8192)
                    if not chunk:
                        break
                    f.write(chunk)
            _, stderr = process.communicate()
            if process.returncode != 0:
                raise Exception(stderr.decode())
            if os.path.getsize(temp_path) == 0:
                raise Exception("Downloaded file is empty")
            print(f"[DOWNLOAD] Success: {os.path.getsize(temp_path)} bytes")
            return temp_path

    except Exception as e:
        if os.path.exists(temp_path):
            os.unlink(temp_path)
        raise e

# ---------- TELEGRAM BOT ----------
def send_message(chat_id, text, reply_markup=None, parse_mode=None):
    data = {"chat_id": chat_id, "text": text}
    if reply_markup:
        data["reply_markup"] = json.dumps(reply_markup)
    if parse_mode:
        data["parse_mode"] = parse_mode
    return requests.post(f"{BASE_URL}/sendMessage", json=data)

def edit_message(chat_id, message_id, text, reply_markup=None, parse_mode=None):
    data = {"chat_id": chat_id, "message_id": message_id, "text": text}
    if reply_markup:
        data["reply_markup"] = json.dumps(reply_markup)
    if parse_mode:
        data["parse_mode"] = parse_mode
    requests.post(f"{BASE_URL}/editMessageText", json=data)

def answer_callback(callback_id, text=None):
    data = {"callback_query_id": callback_id}
    if text:
        data["text"] = text
    requests.post(f"{BASE_URL}/answerCallbackQuery", json=data)

def delete_message(chat_id, message_id):
    requests.post(f"{BASE_URL}/deleteMessage", json={"chat_id": chat_id, "message_id": message_id})

def send_video_file(chat_id, file_path, caption=""):
    with open(file_path, 'rb') as f:
        files = {"video": f}
        data = {"chat_id": chat_id, "caption": caption}
        requests.post(f"{BASE_URL}/sendVideo", data=data, files=files)

def process_update(update):
    if "message" in update:
        msg = update["message"]
        chat_id = msg["chat"]["id"]
        chat_type = msg["chat"]["type"]
        text = msg.get("text", "")

        if text == "/start":
            if chat_type == "private":
                send_message(chat_id, "Send me a YouTube, TikTok, or Instagram link.\n\n"
                                      "• YouTube: I'll ask for quality and send the video.\n"
                                      "• TikTok/Instagram: I'll send the video directly.")
            return

        url_match = re.search(r"(https?://[^\s]+)", text)
        if not url_match:
            return
        url = url_match.group(0)
        platform = detect_platform(url)
        if platform is None:
            return

        status_resp = send_message(chat_id, "⏳ Downloading...")
        if status_resp.status_code == 200:
            status_msg_id = status_resp.json().get('result', {}).get('message_id')
        else:
            status_msg_id = None

        try:
            if platform in ("tiktok", "instagram"):
                download_semaphore.acquire()
                if status_msg_id:
                    edit_message(chat_id, status_msg_id, "⏳ Downloading video (slot acquired)...")
                file_path = download_to_file(url, platform, quality="best")
                if status_msg_id:
                    edit_message(chat_id, status_msg_id, "📤 Uploading to Telegram...")
                send_video_file(chat_id, file_path, caption=f"{platform.capitalize()} video")
                if status_msg_id:
                    delete_message(chat_id, status_msg_id)
                os.unlink(file_path)

            elif platform == "youtube":
                url = clean_youtube_url(url)
                title = get_youtube_title(url)

                if YT_QUALITY_SELECTION:
                    if status_msg_id:
                        delete_message(chat_id, status_msg_id)

                    user_sessions[chat_id] = {"url": url, "title": title}

                    keyboard = []
                    row = []
                    for q in YOUTUBE_QUALITIES.keys():
                        row.append({"text": q, "callback_data": q})
                        if len(row) == 3:
                            keyboard.append(row)
                            row = []
                    if row:
                        keyboard.append(row)
                    reply_markup = {"inline_keyboard": keyboard}

                    sent = requests.post(f"{BASE_URL}/sendMessage", json={
                        "chat_id": chat_id,
                        "text": f"**{title}**\nChoose quality:",
                        "parse_mode": "Markdown",
                        "reply_markup": reply_markup
                    }).json()
                    if sent.get("ok"):
                        user_sessions[chat_id]["message_id"] = sent["result"]["message_id"]
                else:
                    download_semaphore.acquire()
                    if status_msg_id:
                        edit_message(chat_id, status_msg_id, "⏳ Downloading video (slot acquired)...")
                    file_path = download_to_file(url, "youtube", quality="best")
                    if status_msg_id:
                        edit_message(chat_id, status_msg_id, "📤 Uploading to Telegram...")
                    send_video_file(chat_id, file_path, caption=title)
                    if status_msg_id:
                        delete_message(chat_id, status_msg_id)
                    os.unlink(file_path)

        except Exception as e:
            if status_msg_id:
                edit_message(chat_id, status_msg_id, f"❌ Error: {e}")
            else:
                send_message(chat_id, f"❌ Error: {e}")
        finally:
            if platform in ("tiktok", "instagram") or (platform == "youtube" and not YT_QUALITY_SELECTION):
                download_semaphore.release()

    if "callback_query" in update:
        query = update["callback_query"]
        chat_id = query["message"]["chat"]["id"]
        message_id = query["message"]["message_id"]
        callback_id = query["id"]
        chosen = query["data"]

        session = user_sessions.get(chat_id)
        if not session or session.get("message_id") != message_id:
            answer_callback(callback_id, "Session expired. Please send the link again.")
            return

        url = session["url"]
        title = session["title"]
        del user_sessions[chat_id]

        answer_callback(callback_id, f"Downloading {chosen}...")
        edit_message(chat_id, message_id, f"**{title}**\n⏳ Downloading {chosen}...", parse_mode="Markdown")

        try:
            download_semaphore.acquire()
            edit_message(chat_id, message_id, f"**{title}**\n⏳ Downloading {chosen} (slot acquired)...", parse_mode="Markdown")
            file_path = download_to_file(url, "youtube", quality=chosen)
            edit_message(chat_id, message_id, f"**{title}**\n📤 Uploading {chosen} to Telegram...", parse_mode="Markdown")
            send_video_file(chat_id, file_path, caption=f"{title}\n{chosen}")
            delete_message(chat_id, message_id)
            os.unlink(file_path)
        except Exception as e:
            edit_message(chat_id, message_id, f"**{title}**\n❌ Failed:\n{e}", parse_mode="Markdown")
        finally:
            download_semaphore.release()

def bot_polling():
    last_update_id = 0
    print("🤖 Telegram bot polling started.")
    while True:
        try:
            resp = requests.get(
                f"{BASE_URL}/getUpdates",
                params={"offset": last_update_id, "timeout": 30},
                timeout=35
            )
            if resp.status_code != 200:
                print("Error fetching updates:", resp.text)
                time.sleep(5)
                continue
            data = resp.json()
            if data.get("ok"):
                for update in data["result"]:
                    process_update(update)
                    last_update_id = update["update_id"] + 1
            else:
                print("API error:", data)
                time.sleep(5)
        except requests.exceptions.ConnectionError as e:
            print("Connection error:", e)
            time.sleep(5)
        except requests.exceptions.ReadTimeout:
            pass
        except Exception as e:
            print("Error:", e)
            time.sleep(5)

# ---------- FLASK WEB APP ----------
app = Flask(__name__)

@app.route('/')
def index():
    return render_template('index.html')

@app.route('/process', methods=['POST'])
def process():
    data = request.get_json()
    url = data.get('url')
    if not url:
        return jsonify({'error': 'No URL provided'}), 400

    platform = detect_platform(url)
    if platform is None:
        return jsonify({'error': 'Unsupported platform. Only YouTube, TikTok, Instagram.'}), 400

    try:
        if platform == 'youtube':
            url = clean_youtube_url(url)
            title = get_youtube_title(url)
            direct_url = get_youtube_direct_url(url, '720p')  # default quality
            return jsonify({
                'platform': 'youtube',
                'title': title,
                'url': direct_url,
                'original_url': url
            })
        elif platform == 'tiktok':
            direct_url = get_tiktok_direct_url(url)
            title = 'TikTok Video'
            return jsonify({
                'platform': 'tiktok',
                'title': title,
                'url': direct_url,
                'original_url': url
            })
        elif platform == 'instagram':
            direct_url = get_instagram_direct_url(url)
            title = 'Instagram Video'
            return jsonify({
                'platform': 'instagram',
                'title': title,
                'url': direct_url,
                'original_url': url
            })
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/change_quality', methods=['POST'])
def change_quality():
    data = request.get_json()
    url = data.get('url')
    quality = data.get('quality')
    if not url or not quality:
        return jsonify({'error': 'Missing parameters'}), 400
    try:
        url = clean_youtube_url(url)
        direct_url = get_youtube_direct_url(url, quality)
        return jsonify({'url': direct_url})
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/download', methods=['GET'])
def download_video():
    url = request.args.get('url')
    quality = request.args.get('quality', '720p')
    if not url:
        return "Missing URL", 400

    platform = detect_platform(url)
    if platform is None:
        return "Unsupported platform", 400

    print(f"[QUEUE] Waiting for download slot (current: {MAX_CONCURRENT_DOWNLOADS - download_semaphore._value} active)")
    acquired = download_semaphore.acquire(blocking=True)
    if not acquired:
        return "Download queue full, try again later", 503
    print("[DOWNLOAD] Slot acquired, starting stream")

    cmd = [sys.executable, "-m", "yt_dlp", "--js-runtimes", "node"]
    if COOKIES_FILE and os.path.exists(COOKIES_FILE):
        cmd += ["--cookies", COOKIES_FILE]
    cmd += ["--user-agent", USER_AGENT]

    if platform == 'youtube':
        url = clean_youtube_url(url)
        fmt = YOUTUBE_QUALITIES.get(quality, "best")
        cmd += ["-f", fmt]
    else:
        cmd += ["-f", "best"]

    cmd += ["-o", "-", url]

    process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    timeout_seconds = 600
    timer = threading.Timer(timeout_seconds, lambda: process.terminate())
    timer.start()

    filename = "video.mp4"
    if platform == 'youtube':
        try:
            title = get_youtube_title(url)
            title = re.sub(r'[^\x00-\x7f]', '_', title)
            title = re.sub(r'[\\/*?:"<>|]', '', title)[:50]
            filename = f"{title}_{quality}.mp4"
        except:
            pass
    elif platform == 'tiktok':
        filename = "tiktok_video.mp4"
    elif platform == 'instagram':
        filename = "instagram_video.mp4"

    filename = re.sub(r'[^\x00-\x7f]', '_', filename)
    filename = re.sub(r'["]', '', filename)

    def generate():
        try:
            while True:
                chunk = process.stdout.read(8192)
                if not chunk:
                    break
                yield chunk
        except GeneratorExit:
            print("[DOWNLOAD] Client disconnected, terminating process")
            process.terminate()
            raise
        finally:
            timer.cancel()
            process.terminate()
            process.wait()
            download_semaphore.release()
            print("[DOWNLOAD] Stream finished, slot released")

    return Response(
        stream_with_context(generate()),
        headers={
            "Content-Disposition": f"attachment; filename={filename}",
            "Content-Type": "video/mp4"
        }
    )

# ---------- MAIN ----------
if __name__ == "__main__":
    bot_thread = threading.Thread(target=bot_polling, daemon=True)
    bot_thread.start()
    print("🚀 Starting Flask web server on http://0.0.0.0:10177")
    print("📱 Telegram bot is also running in the background")
    app.run(host='0.0.0.0', port=10177, debug=False, threaded=True)