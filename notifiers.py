"""多渠道通知：Telegram、邮件、飞书、Bark，并始终保存 Markdown 文件。"""

from __future__ import annotations

import os
import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import quote

import requests

ROOT = Path(__file__).resolve().parent
OUTPUT_DIR = ROOT / "output"


def save_markdown(markdown: str, stamp: str) -> Path:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    latest = OUTPUT_DIR / "latest.md"
    latest.write_text(markdown, encoding="utf-8")
    dated = OUTPUT_DIR / f"briefing-{stamp}.md"
    dated.write_text(markdown, encoding="utf-8")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(markdown)
            if not markdown.endswith("\n"):
                fh.write("\n")
    return latest


def chunk_text(text: str, limit: int) -> list[str]:
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    buf = ""
    for line in text.splitlines(keepends=True):
        if len(line) > limit:
            if buf:
                chunks.append(buf)
                buf = ""
            for i in range(0, len(line), limit):
                chunks.append(line[i : i + limit])
            continue
        if len(buf) + len(line) > limit:
            chunks.append(buf)
            buf = line
        else:
            buf += line
    if buf:
        chunks.append(buf)
    return chunks


def _post(url: str, **kwargs) -> None:
    resp = requests.post(url, timeout=30, **kwargs)
    if resp.status_code >= 400:
        raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:300]}")


def send_telegram(text: str) -> str:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return "skip"
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    parts = chunk_text(text, 3900)
    for i, part in enumerate(parts, 1):
        prefix = f"({i}/{len(parts)})\n" if len(parts) > 1 else ""
        _post(url, json={"chat_id": chat_id, "text": prefix + part, "disable_web_page_preview": True})
    return f"ok:{len(parts)}"


def send_email(text: str, subject: str) -> str:
    host = os.environ.get("SMTP_HOST", "").strip()
    user = os.environ.get("SMTP_USER", "").strip()
    password = os.environ.get("SMTP_PASS", "").strip()
    to_addr = os.environ.get("EMAIL_TO", "").strip()
    if not (host and user and password and to_addr):
        return "skip"
    port = int(os.environ.get("SMTP_PORT", "587") or "587")
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = user
    msg["To"] = to_addr
    msg.set_content(text)
    recipients = [x.strip() for x in to_addr.split(",") if x.strip()]
    if port == 465:
        with smtplib.SMTP_SSL(host, port, context=ssl.create_default_context(), timeout=30) as smtp:
            smtp.login(user, password)
            smtp.send_message(msg, to_addrs=recipients)
    else:
        with smtplib.SMTP(host, port, timeout=30) as smtp:
            smtp.starttls(context=ssl.create_default_context())
            smtp.login(user, password)
            smtp.send_message(msg, to_addrs=recipients)
    return "ok"


def send_feishu(text: str) -> str:
    webhook = os.environ.get("FEISHU_WEBHOOK_URL", "").strip()
    if not webhook:
        return "skip"
    parts = chunk_text(text, 15000)
    for part in parts:
        _post(webhook, json={"msg_type": "text", "content": {"text": part}})
    return f"ok:{len(parts)}"


def send_bark(text: str, title: str) -> str:
    bark = os.environ.get("BARK_URL", "").strip().rstrip("/")
    if not bark:
        return "skip"
    # Bark 单条不宜过长，推送开头并提示完整内容见文件/邮件。
    body = text if len(text) <= 1800 else text[:1700] + "\n\n…完整简报见 GitHub Actions 摘要或 output/latest.md"
    url = f"{bark}/{quote(title)}/{quote(body)}"
    resp = requests.get(url, timeout=30)
    if resp.status_code >= 400:
        raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:300]}")
    return "ok"


def notify_all(markdown: str, subject: str) -> dict[str, str]:
    results: dict[str, str] = {}
    jobs = {
        "telegram": lambda: send_telegram(markdown),
        "email": lambda: send_email(markdown, subject),
        "feishu": lambda: send_feishu(markdown),
        "bark": lambda: send_bark(markdown, subject),
    }
    for name, fn in jobs.items():
        try:
            results[name] = fn()
        except Exception as exc:  # 单个渠道失败不影响其他渠道
            results[name] = f"error:{exc}"
    return results
