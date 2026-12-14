import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import sqlite3
import tempfile
import threading
from typing import Any, Dict, List, Optional

import requests
from huggingface_hub import HfApi
from telebot import TeleBot

try:
    import pandas as pd  # type: ignore

    HAS_PANDAS = True
except Exception:
    pd = None
    HAS_PANDAS = False


# ============================================================================
# AUTO ENV LOADER (env.txt / .env)
# ============================================================================
def load_env_files() -> None:
    base_dir = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.join(base_dir, "env.txt"),
        os.path.join(base_dir, ".env"),
        os.path.join(os.getcwd(), "env.txt"),
        os.path.join(os.getcwd(), ".env"),
    ]
    seen = set()
    for path in candidates:
        real_p = os.path.abspath(path)
        if real_p in seen or not os.path.isfile(real_p):
            continue
        seen.add(real_p)
        try:
            with open(real_p, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    s = line.strip()
                    if not s or s.startswith("#") or "=" not in s:
                        continue
                    k, v = s.split("=", 1)
                    key = k.strip()
                    val = v.strip()
                    if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
                        val = val[1:-1]
                    if key and key not in os.environ:
                        os.environ[key] = val
        except Exception:
            pass


load_env_files()


# ============================================================================
# CONFIG (Environment Variables + Defaults)
# ============================================================================
BOT_TOKEN = os.getenv(
    "BOT_TOKEN", "8814022473:AAFf8tbMidKZxS4OnWvhduFTSlXuWRsI3EY"
).strip()
HF_TOKEN = os.getenv(
    "HF_TOKEN", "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"
).strip()
HF_REPO_ID = os.getenv("HF_REPO_ID", "Sunnykajaubs/ZAD-AUTO-BASE").strip()
HF_REPO_TYPE = os.getenv("HF_REPO_TYPE", "datasets").strip()
HF_REVISION = os.getenv("HF_REVISION", "main").strip()

ALLOWED_USER_IDS = [
    int(x.strip())
    for x in os.getenv("ALLOWED_USER_IDS", "").split(",")
    if x.strip().isdigit()
]

GITHUB_TOKEN = os.getenv(
    "GITHUB_TOKEN",
    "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",
).strip()
GITHUB_REPO = os.getenv("GITHUB_REPO", "zadosint0-hash/zad-osint-panel").strip()
GITHUB_FILE_PATH = os.getenv("GITHUB_FILE_PATH", "app.py").strip()
GITHUB_BRANCH = os.getenv("GITHUB_BRANCH", "main").strip()

if not BOT_TOKEN or not HF_TOKEN:
    raise RuntimeError("BOT_TOKEN aur HF_TOKEN set karo!")

bot = TeleBot(BOT_TOKEN, parse_mode="HTML")
hf_api = HfApi(token=HF_TOKEN)


# ============================================================================
# AUTO RENDER / WEB PORT SERVER (Agar PORT env set ho to automatic chalega)
# ============================================================================
def start_auto_http_server_if_needed() -> None:
    port_raw = os.getenv("PORT", "").strip()
    if not port_raw.isdigit():
        return
    port = int(port_raw)

    class HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b'{"status":true,"service":"zad-osint-auto-bot"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            return

    def _serve():
        try:
            server = ThreadingHTTPServer(("0.0.0.0", port), HealthHandler)
            server.serve_forever()
        except Exception:
            pass

    threading.Thread(target=_serve, daemon=True).start()


# ============================================================================
# HELPERS
# ============================================================================
def is_authorized(user_id: int) -> bool:
    if not ALLOWED_USER_IDS:
        return True
    return user_id in ALLOWED_USER_IDS


def clean_num(raw: Any) -> str:
    if raw is None:
        return ""
    digits = re.sub(r"\D+", "", str(raw))
    if not digits:
        return ""
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    return digits


def get_next_data_index() -> int:
    max_idx = 0
    try:
        files = hf_api.list_repo_files(
            repo_id=HF_REPO_ID,
            repo_type=HF_REPO_TYPE,
            revision=HF_REVISION,
        )
        for f in files or []:
            base = os.path.basename(str(f))
            m = re.match(r"^data(\d+)\.(parquet|db)$", base, re.IGNORECASE)
            if m:
                idx = int(m.group(1))
                if idx > max_idx:
                    max_idx = idx
    except Exception:
        pass
    return max_idx + 1


def load_json_records(json_path: str) -> List[Dict[str, Any]]:
    with open(json_path, "r", encoding="utf-8", errors="ignore") as f:
        raw = f.read().strip()

    if not raw:
        return []

    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [r if isinstance(r, dict) else {"value": r} for r in parsed]
        if isinstance(parsed, dict):
            for key in ("data", "records", "results", "items", "rows"):
                if isinstance(parsed.get(key), list):
                    return [
                        r if isinstance(r, dict) else {"value": r}
                        for r in parsed[key]
                    ]
            return [parsed]
    except json.JSONDecodeError:
        pass

    rows: List[Dict[str, Any]] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                rows.append(obj)
            else:
                rows.append({"value": obj})
        except json.JSONDecodeError:
            continue
    return rows


def normalize_records_for_db(records: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    normalized: List[Dict[str, str]] = []
    for rec in records:
        mobile_val = ""
        for k in ("mobile", "number", "phone", "tel", "mob"):
            if k in rec and rec[k] is not None:
                c = clean_num(rec[k])
                if c:
                    mobile_val = c
                    break

        if not mobile_val:
            for v in rec.values():
                if isinstance(v, (str, int)):
                    c = clean_num(v)
                    if len(c) >= 10:
                        mobile_val = c
                        break

        normalized.append(
            {
                "mobile": mobile_val,
                "raw_json": json.dumps(rec, ensure_ascii=False, separators=(",", ":")),
            }
        )
    return normalized


def build_parquet_and_sqlite(
    records: List[Dict[str, Any]],
    parquet_out: Optional[str],
    db_out: str,
) -> bool:
    parquet_created = False
    if parquet_out and HAS_PANDAS and pd is not None:
        try:
            df = pd.DataFrame(records)
            df.to_parquet(parquet_out, index=False)
            parquet_created = os.path.exists(parquet_out)
        except Exception:
            parquet_created = False

    if os.path.exists(db_out):
        os.remove(db_out)

    compact_rows = normalize_records_for_db(records)
    conn = sqlite3.connect(db_out)
    cur = conn.cursor()
    cur.execute("PRAGMA journal_mode=MEMORY;")
    cur.execute("PRAGMA synchronous=OFF;")
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            mobile TEXT,
            raw_json TEXT
        )
        """
    )
    cur.executemany(
        "INSERT INTO records (mobile, raw_json) VALUES (?, ?)",
        [(r["mobile"], r["raw_json"]) for r in compact_rows],
    )
    cur.execute("CREATE INDEX IF NOT EXISTS idx_records_mobile ON records(mobile);")
    conn.commit()
    conn.close()
    return parquet_created


def upload_pair_to_hf(
    parquet_path: Optional[str],
    parquet_created: bool,
    db_path: str,
    data_idx: int,
) -> Dict[str, str]:
    pq_name = f"data{data_idx}.parquet"
    db_name = f"data{data_idx}.db"

    pq_url = ""
    if parquet_created and parquet_path and os.path.exists(parquet_path):
        hf_api.upload_file(
            path_or_fileobj=parquet_path,
            path_in_repo=pq_name,
            repo_id=HF_REPO_ID,
            repo_type=HF_REPO_TYPE,
            revision=HF_REVISION,
            commit_message=f"Auto upload {pq_name}",
        )
        pq_url = _hf_resolve_url(pq_name)

    hf_api.upload_file(
        path_or_fileobj=db_path,
        path_in_repo=db_name,
        repo_id=HF_REPO_ID,
        repo_type=HF_REPO_TYPE,
        revision=HF_REVISION,
        commit_message=f"Auto upload {db_name}",
    )

    return {
        "parquet_name": pq_name if pq_url else "(skipped - no pandas/pyarrow)",
        "db_name": db_name,
        "parquet_url": pq_url,
        "db_url": _hf_resolve_url(db_name),
    }


def _hf_resolve_url(filename: str) -> str:
    if HF_REPO_TYPE == "datasets":
        prefix = f"https://huggingface.co/datasets/{HF_REPO_ID}/resolve/{HF_REVISION}"
    elif HF_REPO_TYPE == "spaces":
        prefix = f"https://huggingface.co/spaces/{HF_REPO_ID}/resolve/{HF_REVISION}"
    else:
        prefix = f"https://huggingface.co/{HF_REPO_ID}/resolve/{HF_REVISION}"
    return f"{prefix}/{filename}"


def sync_github_file(parquet_url: str, db_url: str) -> str:
    if not (GITHUB_TOKEN and GITHUB_REPO):
        return "skipped (GitHub env not set)"

    api_url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/{GITHUB_FILE_PATH}"
    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
    }

    r = requests.get(api_url, headers=headers, params={"ref": GITHUB_BRANCH}, timeout=15)
    if r.status_code != 200:
        return f"failed (GET {r.status_code})"

    data = r.json()
    sha = data.get("sha")
    content_b64 = (data.get("content") or "").replace("\n", "")
    if not sha or not content_b64:
        return "failed (missing sha/content)"

    source = base64.b64decode(content_b64).decode("utf-8", errors="ignore")
    start_tag = "// BOT_AUTO_FILES_START"
    end_tag = "// BOT_AUTO_FILES_END"
    if start_tag not in source or end_tag not in source:
        return "skipped (markers not found)"

    additions = []
    if parquet_url and parquet_url not in source:
        additions.append(f'    "{parquet_url}",')
    if db_url and db_url not in source:
        additions.append(f'    "{db_url}",')

    if not additions:
        return "already up-to-date"

    before, rest = source.split(start_tag, 1)
    middle, after = rest.split(end_tag, 1)

    idx_close = middle.rfind("]")
    if idx_close != -1:
        new_middle = (
            middle[:idx_close] + "\n" + "\n".join(additions) + "\n" + middle[idx_close:]
        )
    else:
        new_middle = middle + "\n" + "\n".join(additions) + "\n"

    updated_source = before + start_tag + new_middle + end_tag + after
    payload = {
        "message": f"Auto sync {os.path.basename(db_url)}",
        "content": base64.b64encode(updated_source.encode("utf-8")).decode("utf-8"),
        "sha": sha,
        "branch": GITHUB_BRANCH,
    }

    put_r = requests.put(api_url, headers=headers, json=payload, timeout=15)
    if put_r.status_code in (200, 201):
        return "updated"
    return f"failed (PUT {put_r.status_code})"


# ============================================================================
# BOT HANDLERS
# ============================================================================
@bot.message_handler(commands=["start", "status"])
def handle_start(message):
    if not is_authorized(message.from_user.id):
        return
    next_idx = get_next_data_index()
    bot.reply_to(
        message,
        f"<b>ZAD OSINT Auto All Bot</b>\n\n"
        f"Repo: <code>{HF_REPO_ID}</code> ({HF_REPO_TYPE})\n"
        f"Next Slot: <code>data{next_idx}.parquet</code> + <code>data{next_idx}.db</code>\n\n"
        f"Mujhe apni <b>.json</b> file bhejo—main auto-convert karke seedha Hugging Face par upload kar dunga.",
    )


@bot.message_handler(content_types=["document"])
def handle_document(message):
    if not is_authorized(message.from_user.id):
        bot.reply_to(message, "Access denied.")
        return

    doc = message.document
    file_name = (doc.file_name or "input.json").lower()
    if not file_name.endswith((".json", ".jsonl", ".txt")):
        bot.reply_to(message, "Kripya ek valid <b>.json</b> file bhejo.")
        return

    status_msg = bot.reply_to(message, "JSON download aur convert ho rahi hai...")

    json_tmp: Optional[str] = None
    pq_tmp: Optional[str] = None
    db_tmp: Optional[str] = None

    try:
        file_info = bot.get_file(doc.file_id)
        dl_url = f"https://api.telegram.org/file/bot{BOT_TOKEN}/{file_info.file_path}"
        resp = requests.get(dl_url, timeout=60)
        resp.raise_for_status()

        with tempfile.NamedTemporaryFile(suffix=".json", dir="/tmp", delete=False) as jf:
            json_tmp = jf.name
            jf.write(resp.content)

        records = load_json_records(json_tmp)
        if not records:
            bot.edit_message_text(
                "JSON file mein koi valid records nahi mile.",
                chat_id=status_msg.chat.id,
                message_id=status_msg.message_id,
            )
            return

        next_idx = get_next_data_index()
        with tempfile.NamedTemporaryFile(suffix=".parquet", dir="/tmp", delete=False) as pf:
            pq_tmp = pf.name
        with tempfile.NamedTemporaryFile(suffix=".db", dir="/tmp", delete=False) as df_tmp:
            db_tmp = df_tmp.name

        bot.edit_message_text(
            f"<code>data{next_idx}</code> convert ho raha hai ({len(records)} rows)...",
            chat_id=status_msg.chat.id,
            message_id=status_msg.message_id,
        )

        pq_ok = build_parquet_and_sqlite(records, pq_tmp, db_tmp)

        bot.edit_message_text(
            f"Hugging Face par <code>data{next_idx}</code> upload ho raha hai...",
            chat_id=status_msg.chat.id,
            message_id=status_msg.message_id,
        )

        uploaded = upload_pair_to_hf(pq_tmp, pq_ok, db_tmp, next_idx)
        gh_status = sync_github_file(uploaded["parquet_url"], uploaded["db_url"])

        pq_line = (
            f"Parquet URL:\n<code>{uploaded['parquet_url']}</code>\n"
            if uploaded["parquet_url"]
            else "Parquet: <code>skipped</code>\n"
        )

        bot.edit_message_text(
            f"<b>Upload Complete!</b>\n\n"
            f"Records: <b>{len(records)}</b>\n"
            f"Parquet: <code>{uploaded['parquet_name']}</code>\n"
            f"SQLite DB: <code>{uploaded['db_name']}</code>\n"
            f"GitHub Sync: <code>{gh_status}</code>\n\n"
            f"{pq_line}"
            f"DB URL:\n<code>{uploaded['db_url']}</code>",
            chat_id=status_msg.chat.id,
            message_id=status_msg.message_id,
        )
    except Exception as e:
        bot.edit_message_text(
            f"Error: <code>{str(e)[:400]}</code>",
            chat_id=status_msg.chat.id,
            message_id=status_msg.message_id,
        )
    finally:
        for p in (json_tmp, pq_tmp, db_tmp):
            if p and os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass


if __name__ == "__main__":
    start_auto_http_server_if_needed()
    print("Auto All Bot running...")
    bot.infinity_polling(skip_pending=True, timeout=30, long_polling_timeout=25)
