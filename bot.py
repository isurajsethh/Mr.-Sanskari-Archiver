import os
import shutil
import subprocess
import tempfile
import threading
import zipfile
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import pyzipper
from flask import Flask
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

BOT_TOKEN = os.environ["BOT_TOKEN"]
OWNER_ID = int(os.environ.get("OWNER_ID", "8283878643"))
PORT = int(os.environ.get("PORT", "10000"))

ARCHIVE_EXTS = (
    ".zip", ".rar", ".7z", ".tar", ".tar.gz", ".tgz",
    ".tar.bz2", ".tar.xz", ".gz", ".bz2", ".xz", ".cbz", ".cbr"
)

health_app = Flask(__name__)

@health_app.get("/")
@health_app.get("/health")
def health():
    return "OK - Mr. Sanskari Archiver", 200

def run_health_server():
    health_app.run(host="0.0.0.0", port=PORT, use_reloader=False)

@dataclass
class UserSession:
    mode: Optional[str] = None
    files: List[str] = field(default_factory=list)
    total_bytes: int = 0
    pending_archive: Optional[str] = None
    pending_lock_source: Optional[str] = None
    temp_dirs: List[str] = field(default_factory=list)
    jobs_done: int = 0

SESSIONS: Dict[int, UserSession] = {}

def get_session(user_id: int) -> UserSession:
    if user_id not in SESSIONS:
        SESSIONS[user_id] = UserSession()
    return SESSIONS[user_id]

def cleanup_session_dirs(session: UserSession):
    for d in session.temp_dirs:
        shutil.rmtree(d, ignore_errors=True)
    session.temp_dirs.clear()

def reset_session(session: UserSession):
    cleanup_session_dirs(session)
    session.mode = None
    session.files.clear()
    session.total_bytes = 0
    session.pending_archive = None
    session.pending_lock_source = None

def is_owner(update: Update) -> bool:
    user = update.effective_user
    return bool(user and user.id == OWNER_ID)

def styled_button(text: str, callback_data: str, style: Optional[str] = None) -> InlineKeyboardButton:
    kwargs = {"text": text, "callback_data": callback_data}
    if style and "style" in InlineKeyboardButton.__init__.__code__.co_varnames:
        kwargs["style"] = style
    return InlineKeyboardButton(**kwargs)

def start_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            styled_button("📦 CREATE ZIP", "mode_create", "success"),
            styled_button("📂 EXTRACT ZIP", "mode_extract", "primary"),
        ],
        [
            styled_button("🔐 LOCK / UNLOCK ZIP", "mode_lock", "danger"),
        ],
        [
            styled_button("📊 STATS", "cmd_stats", "primary"),
            styled_button("🧹 CLEAN TEMP", "cmd_clean", "danger"),
        ],
    ])

def create_batch_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            styled_button("➕ Aur File Jode", "batch_add_more", "primary"),
            styled_button("🔒 Add Password", "batch_lock_zip", "danger"),
        ],
        [
            styled_button("📦 Create Direct Zip", "batch_direct_zip", "success"),
            styled_button("❌ Cancel", "cmd_clean", "danger"),
        ],
    ])

def doc_quick_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            styled_button("📂 Unzip", "doc_unzip", "success"),
            styled_button("🔐 Add Password", "doc_lock", "danger"),
        ]
    ])

def is_archive_name(name: str) -> bool:
    low = name.lower()
    return any(low.endswith(ext) for ext in ARCHIVE_EXTS)

def is_zip_encrypted(path: str) -> bool:
    try:
        with zipfile.ZipFile(path, "r") as zf:
            return any(info.flag_bits & 0x1 for info in zf.infolist())
    except Exception:
        return False

def create_zip_file(file_paths: List[str], out_path: str, password: Optional[str] = None):
    if password:
        with pyzipper.AESZipFile(
            out_path, "w", compression=pyzipper.ZIP_DEFLATED, encryption=pyzipper.WZ_AES
        ) as zf:
            zf.setpassword(password.encode("utf-8"))
            for p in file_paths:
                zf.write(p, arcname=os.path.basename(p))
    else:
        with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for p in file_paths:
                zf.write(p, arcname=os.path.basename(p))

def extract_archive(archive_path: str, out_dir: str, password: Optional[str] = None) -> tuple[bool, str]:
    low = archive_path.lower()
    if low.endswith(".zip"):
        try:
            with pyzipper.AESZipFile(archive_path, "r") as zf:
                if password:
                    zf.setpassword(password.encode("utf-8"))
                zf.extractall(out_dir)
            return True, "OK"
        except RuntimeError:
            return False, "LOCKED_OR_WRONG_PASSWORD"
        except Exception as e:
            return False, str(e)

    cmd = ["7z", "x", archive_path, f"-o{out_dir}", "-y"]
    if password:
        cmd.insert(2, f"-p{password}")
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode == 0:
        return True, "OK"
    err = (proc.stderr or proc.stdout or "").lower()
    if "password" in err or "encrypted" in err or "wrong" in err:
        return False, "LOCKED_OR_WRONG_PASSWORD"
    return False, proc.stderr.strip() or "Extraction failed"

def collect_files(root_dir: str) -> List[str]:
    found = []
    for root, _, files in os.walk(root_dir):
        for fn in sorted(files):
            found.append(os.path.join(root, fn))
    return found

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update):
        return
    session = get_session(OWNER_ID)
    reset_session(session)
    text = (
        "📦 <b>MR. SANSKARI ARCHIVER</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Hello Suraj! Welcome to your Personal Archive Assistant.\n"
        f"🔒 <b>OWNER ONLY ACCESS VERIFIED</b> (ID: <code>{OWNER_ID}</code>)\n\n"
        "Select an option below to start:\n"
        "1️⃣ <b>Create Zip</b> - Batch multiple files into a secure archive\n"
        "2️⃣ <b>Extract Zip</b> - Unzip/extract files with instant preview\n"
        "3️⃣ <b>Lock / Unlock Zip</b> - Add password or unlock archives"
    )
    await update.message.reply_text(text, parse_mode="HTML", reply_markup=start_keyboard())

async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update):
        return
    session = get_session(OWNER_ID)
    await update.message.reply_text(
        f"📊 Mode: <code>{session.mode or 'idle'}</code> | Batch: <code>{len(session.files)}</code> | "
        f"Temp dirs: <code>{len(session.temp_dirs)}</code> | Jobs: <code>{session.jobs_done}</code>",
        parse_mode="HTML",
    )

async def cmd_clean(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update):
        return
    reset_session(get_session(OWNER_ID))
    await update.message.reply_text("🧹 Temp storage cleared (0 bytes left).")

async def cmd_formats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update):
        return
    await update.message.reply_text(
        "📁 <b>Supported Formats</b>\n"
        "• Extract/Unlock: .zip, .rar, .7z, .tar, .tar.gz, .tgz, .tar.bz2, .tar.xz, .gz, .cbz, .cbr\n"
        "• Create/Lock: .zip (normal / AES), .7z",
        parse_mode="HTML",
    )

async def cmd_ping(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update):
        return
    await update.message.reply_text("⚡ Mr. Sanskari Archiver is UP & ZERO-STORAGE clean.")

async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update):
        return
    query = update.callback_query
    await query.answer()
    data = query.data
    session = get_session(OWNER_ID)

    if data == "mode_create":
        reset_session(session)
        session.mode = "create_wait"
        await query.message.reply_text("📦 Apna file bheje (Create Zip session start).")
    elif data == "mode_extract":
        reset_session(session)
        session.mode = "extract_wait"
        await query.message.reply_text("📂 Extract karne ke liye archive file bheje.")
    elif data == "mode_lock":
        reset_session(session)
        session.mode = "lock_wait"
        await query.message.reply_text("🔐 Lock ya Unlock karne ke liye file/archive bheje.")
    elif data == "cmd_stats":
        await query.message.reply_text(
            f"📊 Mode: {session.mode or 'idle'} | Batch: {len(session.files)} | Temp dirs: {len(session.temp_dirs)} | Jobs: {session.jobs_done}"
        )
    elif data == "cmd_clean":
        reset_session(session)
        await query.message.reply_text("🧹 Temp storage puri tarah clean kar diya gaya.")
    elif data == "batch_add_more":
        session.mode = "create_batch"
        await query.message.reply_text("➕ Apna aur agla file bhejiye.")
    elif data == "batch_direct_zip":
        if not session.files:
            await query.message.reply_text("⚠️ Pehle kam se kam 1 file bheje.")
            return
        await finalize_create_zip(query.message, session, password=None)
    elif data == "batch_lock_zip":
        if not session.files:
            await query.message.reply_text("⚠️ Pehle kam se kam 1 file bheje.")
            return
        session.mode = "wait_create_pw"
        await query.message.reply_text("🔑 Zip ke liye 1 password bheje:")
    elif data == "doc_unzip" and session.pending_archive:
        await run_extract_flow(query.message, session, session.pending_archive, password=None)
    elif data == "doc_lock" and session.pending_lock_source:
        session.mode = "doc_action_wait_pw"
        await query.message.reply_text("🔑 File lock karne ke liye 1 password bheje:")

async def on_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update):
        return
    doc = update.message.document
    if not doc:
        return
    session = get_session(OWNER_ID)
    file_name = doc.file_name or "file.bin"

    job_dir = tempfile.mkdtemp(prefix="sanskari_")
    session.temp_dirs.append(job_dir)
    local_path = os.path.join(job_dir, file_name)
    tg_file = await doc.get_file()
    await tg_file.download_to_drive(custom_path=local_path)

    if session.mode in ("create_wait", "create_batch"):
        session.files.append(local_path)
        session.total_bytes += doc.file_size or 0
        session.mode = "create_batch"
        await update.message.reply_text(
            f"✅ File process hua: <code>{file_name}</code>\nTotal files: <b>{len(session.files)}</b>",
            parse_mode="HTML",
            reply_markup=create_batch_keyboard(),
        )
        return

    if session.mode == "extract_wait":
        await run_extract_flow(update.message, session, local_path, password=None)
        return

    if session.mode == "lock_wait":
        if is_archive_name(file_name) and file_name.lower().endswith(".zip") and is_zip_encrypted(local_path):
            session.pending_archive = local_path
            session.mode = "wait_extract_pw"
            await update.message.reply_text("🔒 Locked ZIP detected — please enter the password:")
        else:
            session.pending_lock_source = local_path
            session.mode = "doc_action_wait_pw"
            await update.message.reply_text("🔑 Lock karne ke liye 1 password bheje:")
        return

    session.pending_archive = local_path
    session.pending_lock_source = local_path
    await update.message.reply_text(
        f"📄 <code>{file_name}</code> received.",
        parse_mode="HTML",
        reply_markup=doc_quick_keyboard(),
    )

async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update):
        return
    text = (update.message.text or "").strip()
    if not text:
        return
    session = get_session(OWNER_ID)

    if session.mode == "wait_create_pw":
        await finalize_create_zip(update.message, session, password=text)
    elif session.mode == "doc_action_wait_pw" and session.pending_lock_source:
        session.files = [session.pending_lock_source]
        await finalize_create_zip(update.message, session, password=text)
    elif session.mode == "wait_extract_pw" and session.pending_archive:
        await run_extract_flow(update.message, session, session.pending_archive, password=text)

async def finalize_create_zip(message, session: UserSession, password: Optional[str]):
    out_dir = tempfile.mkdtemp(prefix="sanskari_out_")
    session.temp_dirs.append(out_dir)
    out_zip = os.path.join(out_dir, "Mr_Sanskari_Archive.zip")
    try:
        create_zip_file(session.files, out_zip, password=password)
        caption = "🔐 Locked ZIP ready." if password else "📦 ZIP ready."
        with open(out_zip, "rb") as f:
            await message.reply_document(document=f, filename="Mr_Sanskari_Archive.zip", caption=caption)
        session.jobs_done += 1
    finally:
        reset_session(session)

async def run_extract_flow(message, session: UserSession, archive_path: str, password: Optional[str]):
    extract_dir = tempfile.mkdtemp(prefix="sanskari_ext_")
    session.temp_dirs.append(extract_dir)
    try:
        ok, status = extract_archive(archive_path, extract_dir, password=password)
        if not ok:
            if status == "LOCKED_OR_WRONG_PASSWORD":
                session.pending_archive = archive_path
                session.mode = "wait_extract_pw"
                ext_label = os.path.splitext(archive_path)[1].lstrip(".").upper() or "ARCHIVE"
                await message.reply_text(f"🔒 Locked {ext_label} — please enter the password:")
            else:
                await message.reply_text(f"❌ Extract error: {status}")
                reset_session(session)
            return

        files = collect_files(extract_dir)
        await message.reply_text(f"📂 Total files found: <b>{len(files)}</b>", parse_mode="HTML")
        for fp in files:
            rel_name = os.path.relpath(fp, extract_dir)
            with open(fp, "rb") as f:
                await message.reply_document(document=f, filename=os.path.basename(fp), caption=rel_name)
        session.jobs_done += 1
        reset_session(session)
    except Exception as e:
        await message.reply_text(f"❌ Failed: {e}")
        reset_session(session)

def main():
    threading.Thread(target=run_health_server, daemon=True).start()
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("stats", cmd_stats))
    app.add_handler(CommandHandler("clean", cmd_clean))
    app.add_handler(CommandHandler("formats", cmd_formats))
    app.add_handler(CommandHandler("ping", cmd_ping))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.Document.ALL, on_document))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()