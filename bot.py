import os
import re
import shutil
import subprocess
import tempfile
import threading
import zipfile
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set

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
DEFAULT_ADMINS: Set[int] = {OWNER_ID, 5472053812, 7799724380}
PORT = int(os.environ.get("PORT", "10000"))

ARCHIVE_EXTS = (
    ".zip", ".rar", ".7z", ".tar", ".tar.gz", ".tgz",
    ".tar.bz2", ".tar.xz", ".gz", ".bz2", ".xz", ".cbz", ".cbr",
)

health_app = Flask(__name__)


@health_app.get("/")
@health_app.get("/health")
def health():
    return "OK - Mr. Sanskari Archiver", 200


def run_health_server():
    health_app.run(host="0.0.0.0", port=PORT, use_reloader=False)


def sanitize_filename(raw_name: str, fallback: str = "Mr_Sanskari_File") -> str:
    name = raw_name.strip()
    name = re.sub(r'[\\/:*?"<>|]+', "_", name).strip(" .")
    return name or fallback


def sanitize_zip_name(raw_name: str) -> str:
    name = raw_name.strip()
    if name.lower().endswith(".zip"):
        name = name[:-4]
    return sanitize_filename(name, "Mr_Sanskari_Archive")


@dataclass
class UserSession:
    mode: Optional[str] = None
    zip_name: Optional[str] = None
    files: List[str] = field(default_factory=list)
    total_bytes: int = 0
    pending_archive: Optional[str] = None
    pending_lock_source: Optional[str] = None
    pending_rename_path: Optional[str] = None
    pending_rename_name: Optional[str] = None
    create_file_name: Optional[str] = None
    text_parts: List[str] = field(default_factory=list)
    temp_dirs: List[str] = field(default_factory=list)
    jobs_done: int = 0


SESSIONS: Dict[int, UserSession] = {}
AUTHORIZED_USERS: Set[int] = set(DEFAULT_ADMINS)


def get_session(user_id: int) -> UserSession:
    if user_id not in SESSIONS:
        SESSIONS[user_id] = UserSession()
    return SESSIONS[user_id]


def cleanup_session_dirs(session: UserSession):
    for d in list(session.temp_dirs):
        shutil.rmtree(d, ignore_errors=True)
    session.temp_dirs.clear()


def reset_session(session: UserSession):
    cleanup_session_dirs(session)
    session.mode = None
    session.zip_name = None
    session.files.clear()
    session.total_bytes = 0
    session.pending_archive = None
    session.pending_lock_source = None
    session.pending_rename_path = None
    session.pending_rename_name = None
    session.create_file_name = None
    session.text_parts.clear()


def is_authorized(update: Update) -> bool:
    user = update.effective_user
    return bool(user and user.id in AUTHORIZED_USERS)


def start_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("📦 CREATE ZIP", callback_data="mode_create"),
            InlineKeyboardButton("📂 EXTRACT ZIP", callback_data="mode_extract"),
        ],
        [
            InlineKeyboardButton("🔐 LOCK / UNLOCK ZIP", callback_data="mode_lock"),
        ],
        [
            InlineKeyboardButton("✏️ RENAME FILE", callback_data="mode_rename"),
            InlineKeyboardButton("📝 CREATE FILE", callback_data="mode_create_file"),
        ],
        [
            InlineKeyboardButton("📊 STATS", callback_data="cmd_stats"),
            InlineKeyboardButton("🧹 CLEAN TEMP", callback_data="cmd_clean"),
        ],
    ])


def create_batch_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("➕ Aur File Jode", callback_data="batch_add_more"),
            InlineKeyboardButton("🔒 Add Password", callback_data="batch_lock_zip"),
        ],
        [
            InlineKeyboardButton("📦 Create Direct Zip", callback_data="batch_direct_zip"),
            InlineKeyboardButton("❌ Cancel", callback_data="cmd_clean"),
        ],
    ])


def create_file_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("💾 Save File", callback_data="cf_save"),
            InlineKeyboardButton("➕ Next Part", callback_data="cf_next"),
        ],
        [
            InlineKeyboardButton("↩️ Undo Last", callback_data="cf_undo"),
            InlineKeyboardButton("❌ Cancel", callback_data="cmd_clean"),
        ],
    ])


def doc_quick_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("📂 Unzip", callback_data="doc_unzip"),
            InlineKeyboardButton("🔐 Add Password", callback_data="doc_lock"),
        ],
        [
            InlineKeyboardButton("✏️ Rename", callback_data="doc_rename"),
        ],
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


async def add_item_to_batch(message, session: UserSession, local_path: str, label: str, size_bytes: int):
    session.files.append(local_path)
    session.total_bytes += size_bytes
    session.mode = "create_batch"
    zip_out = f"{sanitize_zip_name(session.zip_name or 'Mr_Sanskari_Archive')}.zip"
    await message.reply_text(
        f"✅ Add hua: <code>{label}</code>\n"
        f"📦 Target ZIP: <code>{zip_out}</code>\n"
        f"Total items: <b>{len(session.files)}</b>",
        parse_mode="HTML",
        reply_markup=create_batch_keyboard(),
    )


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update):
        return
    uid = update.effective_user.id
    session = get_session(uid)
    reset_session(session)
    role = "OWNER" if uid == OWNER_ID else "ADMIN"
    text = (
        "📦 <b>MR. SANSKARI ARCHIVER</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"Welcome! Access: <b>{role}</b> (ID: <code>{uid}</code>)\n\n"
        "1️⃣ <b>Create Zip</b> - Name ZIP & batch any files/photos/APKs\n"
        "2️⃣ <b>Extract Zip</b> - Unzip/extract with instant preview\n"
        "3️⃣ <b>Lock / Unlock Zip</b> - Encrypt or unlock archives\n"
        "4️⃣ <b>Rename File</b> - Rename any file & keep/set extension\n"
        "5️⃣ <b>Create File</b> - Multi-part text/code buffer to file"
    )
    await update.message.reply_text(text, parse_mode="HTML", reply_markup=start_keyboard())


async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update):
        return
    uid = update.effective_user.id
    session = get_session(uid)
    await update.message.reply_text(
        f"📊 Mode: <code>{session.mode or 'idle'}</code> | ZIP: <code>{session.zip_name or '-'}</code> | "
        f"Parts: <code>{len(session.text_parts)}</code> | Batch: <code>{len(session.files)}</code> | "
        f"Temp dirs: <code>{len(session.temp_dirs)}</code> | Jobs: <code>{session.jobs_done}</code>",
        parse_mode="HTML",
    )


async def cmd_clean(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update):
        return
    reset_session(get_session(update.effective_user.id))
    await update.message.reply_text("🧹 Temp storage cleared (0 bytes left).")


async def cmd_formats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update):
        return
    await update.message.reply_text(
        "📁 <b>Supported Formats</b>\n"
        "• Extract/Unlock: .zip, .rar, .7z, .tar, .tar.gz, .tgz, .tar.bz2, .tar.xz, .gz, .cbz, .cbr\n"
        "• Create/Lock: .zip (normal / AES)\n"
        "• Rename File: Any file/photo/APK/PDF/archive\n"
        "• Create File: .txt, .py, .html, .css, .js, .json, .md, .csv, etc.",
        parse_mode="HTML",
    )


async def cmd_ping(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update):
        return
    await update.message.reply_text("⚡ Mr. Sanskari Archiver is UP & ZERO-STORAGE clean.")


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update):
        return
    query = update.callback_query
    await query.answer()
    data = query.data
    uid = update.effective_user.id
    session = get_session(uid)

    if data == "mode_create":
        reset_session(session)
        session.mode = "create_wait_name"
        await query.message.reply_text(
            "✏️ Sabse pehle <b>ZIP file ka naam</b> bheje (jaise: <code>Sanskari_Pack</code>):",
            parse_mode="HTML",
        )
    elif data == "mode_extract":
        reset_session(session)
        session.mode = "extract_wait"
        await query.message.reply_text("📂 Extract karne ke liye archive file bheje.")
    elif data == "mode_lock":
        reset_session(session)
        session.mode = "lock_wait"
        await query.message.reply_text("🔐 Lock ya Unlock karne ke liye file/archive bheje.")
    elif data == "mode_rename":
        reset_session(session)
        session.mode = "rename_wait_file"
        await query.message.reply_text("✏️ Rename karne ke liye koi bhi file ya photo bheje.")
    elif data == "mode_create_file":
        reset_session(session)
        session.mode = "create_file_wait_name"
        await query.message.reply_text(
            "📝 Banane wali file ka <b>naam + extension</b> bheje (jaise: <code>notes.txt</code>, <code>app.py</code>, <code>index.html</code>):",
            parse_mode="HTML",
        )
    elif data == "cmd_stats":
        await query.message.reply_text(
            f"📊 Mode: {session.mode or 'idle'} | ZIP: {session.zip_name or '-'} | "
            f"Parts: {len(session.text_parts)} | Batch: {len(session.files)} | "
            f"Temp dirs: {len(session.temp_dirs)} | Jobs: {session.jobs_done}"
        )
    elif data == "cmd_clean":
        reset_session(session)
        await query.message.reply_text("🧹 Temp storage puri tarah clean kar diya gaya.")
    elif data == "batch_add_more":
        session.mode = "create_batch"
        await query.message.reply_text("➕ Apna aur agla file, photo ya APK bhejiye.")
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
    elif data == "cf_next":
        session.mode = "create_file_buffer"
        await query.message.reply_text(
            f"➕ Part <b>{len(session.text_parts) + 1}</b> ke liye text/code paste karein.",
            parse_mode="HTML",
            reply_markup=create_file_keyboard(),
        )
    elif data == "cf_undo":
        if not session.text_parts:
            await query.message.reply_text("⚠️ Buffer khali hai.")
            return
        removed = session.text_parts.pop()
        await query.message.reply_text(
            f"↩️ Last part removed ({len(removed)} chars). Remaining parts: <b>{len(session.text_parts)}</b>",
            parse_mode="HTML",
            reply_markup=create_file_keyboard(),
        )
    elif data == "cf_save":
        if not session.text_parts:
            await query.message.reply_text("⚠️ Pehle kam se kam 1 text part bheje.")
            return
        await finalize_created_file(query.message, session)
    elif data == "doc_unzip" and session.pending_archive:
        await run_extract_flow(query.message, session, session.pending_archive, password=None)
    elif data == "doc_lock" and session.pending_lock_source:
        session.mode = "doc_action_wait_pw"
        await query.message.reply_text("🔑 File lock karne ke liye 1 password bheje:")
    elif data == "doc_rename" and session.pending_rename_path:
        session.mode = "rename_wait_name"
        await query.message.reply_text(
            f"📄 Original: <code>{session.pending_rename_name}</code>\nNeeche naya naam likhein:",
            parse_mode="HTML",
        )


async def on_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update) or not update.message.photo:
        return
    session = get_session(update.effective_user.id)
    photo = update.message.photo[-1]
    job_dir = tempfile.mkdtemp(prefix="sanskari_img_")
    session.temp_dirs.append(job_dir)
    file_name = f"photo_{len(session.files) + 1}.jpg"
    local_path = os.path.join(job_dir, file_name)
    tg_file = await photo.get_file()
    await tg_file.download_to_drive(custom_path=local_path)

    if session.mode in ("create_wait_name", "create_wait", "create_batch"):
        if not session.zip_name:
            session.zip_name = "Mr_Sanskari_Archive"
        await add_item_to_batch(update.message, session, local_path, file_name, photo.file_size or 0)
        return

    if session.mode == "rename_wait_file":
        session.pending_rename_path = local_path
        session.pending_rename_name = file_name
        session.mode = "rename_wait_name"
        await update.message.reply_text(
            f"📄 Original naam: <code>{file_name}</code>\nNeeche iska naya naam likhein:",
            parse_mode="HTML",
        )
        return

    session.pending_lock_source = local_path
    session.pending_rename_path = local_path
    session.pending_rename_name = file_name
    await update.message.reply_text(
        f"🖼️ <code>{file_name}</code> received.",
        parse_mode="HTML",
        reply_markup=doc_quick_keyboard(),
    )


async def on_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update):
        return
    doc = update.message.document
    if not doc:
        return
    session = get_session(update.effective_user.id)
    file_name = doc.file_name or "file.bin"

    job_dir = tempfile.mkdtemp(prefix="sanskari_")
    session.temp_dirs.append(job_dir)
    local_path = os.path.join(job_dir, file_name)
    tg_file = await doc.get_file()
    await tg_file.download_to_drive(custom_path=local_path)

    if session.mode in ("create_wait", "create_batch"):
        if not session.zip_name:
            session.zip_name = "Mr_Sanskari_Archive"
        await add_item_to_batch(update.message, session, local_path, file_name, doc.file_size or 0)
        return

    if session.mode == "rename_wait_file":
        session.pending_rename_path = local_path
        session.pending_rename_name = file_name
        session.mode = "rename_wait_name"
        await update.message.reply_text(
            f"📄 Original naam: <code>{file_name}</code>\nNeeche iska naya naam likhein:",
            parse_mode="HTML",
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
    session.pending_rename_path = local_path
    session.pending_rename_name = file_name
    await update.message.reply_text(
        f"📄 <code>{file_name}</code> received.",
        parse_mode="HTML",
        reply_markup=doc_quick_keyboard(),
    )


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update):
        return
    raw_text = update.message.text
    if raw_text is None:
        return
    session = get_session(update.effective_user.id)

    if session.mode == "create_file_buffer":
        session.text_parts.append(raw_text)
        total_chars = sum(len(p) for p in session.text_parts)
        await update.message.reply_text(
            f"✅ Part <b>{len(session.text_parts)}</b> saved ({len(raw_text)} chars | Total: <b>{total_chars}</b> chars)\n"
            f"Target: <code>{session.create_file_name}</code>",
            parse_mode="HTML",
            reply_markup=create_file_keyboard(),
        )
        return

    text = raw_text.strip()
    if not text:
        return

    if session.mode == "create_wait_name":
        session.zip_name = sanitize_zip_name(text)
        session.mode = "create_wait"
        await update.message.reply_text(
            f"📦 ZIP naam set: <code>{session.zip_name}.zip</code>\n"
            "Ab photo, APK, document ya koi bhi file bheje.",
            parse_mode="HTML",
        )
        return

    if session.mode == "create_file_wait_name":
        fname = sanitize_filename(text, "notes.txt")
        if "." not in fname:
            fname = f"{fname}.txt"
        session.create_file_name = fname
        session.text_parts.clear()
        session.mode = "create_file_buffer"
        await update.message.reply_text(
            f"📝 File set: <code>{fname}</code>\n"
            "Ab text/code paste karein (2-3 parts aayein to bhi order safe rahega). Sab hone par <b>Save File</b> dabayein.",
            parse_mode="HTML",
            reply_markup=create_file_keyboard(),
        )
        return

    if session.mode == "rename_wait_name" and session.pending_rename_path:
        old_name = session.pending_rename_name or os.path.basename(session.pending_rename_path)
        old_ext = os.path.splitext(old_name)[1]
        new_name = sanitize_filename(text, old_name)
        if "." not in new_name and old_ext:
            new_name = f"{new_name}{old_ext}"
        await finalize_rename_file(update.message, session, session.pending_rename_path, new_name)
        return

    if session.mode == "wait_create_pw":
        await finalize_create_zip(update.message, session, password=text)
    elif session.mode == "doc_action_wait_pw" and session.pending_lock_source:
        session.files = [session.pending_lock_source]
        await finalize_create_zip(update.message, session, password=text)
    elif session.mode == "wait_extract_pw" and session.pending_archive:
        await run_extract_flow(update.message, session, session.pending_archive, password=text)


async def finalize_rename_file(message, session: UserSession, src_path: str, new_filename: str):
    out_dir = tempfile.mkdtemp(prefix="sanskari_ren_")
    session.temp_dirs.append(out_dir)
    dst_path = os.path.join(out_dir, new_filename)
    try:
        shutil.copy2(src_path, dst_path)
        with open(dst_path, "rb") as f:
            await message.reply_document(
                document=f,
                filename=new_filename,
                caption=f"✏️ Renamed: {new_filename}",
            )
        session.jobs_done += 1
    finally:
        reset_session(session)


async def finalize_created_file(message, session: UserSession):
    out_dir = tempfile.mkdtemp(prefix="sanskari_cf_")
    session.temp_dirs.append(out_dir)
    filename = sanitize_filename(session.create_file_name or "notes.txt", "notes.txt")
    out_path = os.path.join(out_dir, filename)
    try:
        content = "".join(session.text_parts)
        with open(out_path, "w", encoding="utf-8", newline="") as f:
            f.write(content)
        with open(out_path, "rb") as f:
            await message.reply_document(
                document=f,
                filename=filename,
                caption=f"📝 File ready: {filename} ({len(session.text_parts)} parts)",
            )
        session.jobs_done += 1
    finally:
        reset_session(session)


async def finalize_create_zip(message, session: UserSession, password: Optional[str]):
    out_dir = tempfile.mkdtemp(prefix="sanskari_out_")
    session.temp_dirs.append(out_dir)
    base_name = sanitize_zip_name(session.zip_name or "Mr_Sanskari_Archive")
    out_filename = f"{base_name}.zip"
    out_zip = os.path.join(out_dir, out_filename)
    try:
        create_zip_file(session.files, out_zip, password=password)
        caption = f"🔐 Locked ZIP ready: {out_filename}" if password else f"📦 ZIP ready: {out_filename}"
        with open(out_zip, "rb") as f:
            await message.reply_document(document=f, filename=out_filename, caption=caption)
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
    app.add_handler(MessageHandler(filters.PHOTO, on_photo))
    app.add_handler(MessageHandler(filters.Document.ALL, on_document))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
