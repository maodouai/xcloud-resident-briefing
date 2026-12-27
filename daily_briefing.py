#!/usr/bin/env python3
"""云居民每日简报：抓取公开源，筛选近 24–48 小时动态，生成简体中文简报并推送。"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote_plus, urljoin, urlparse, urlunparse

import feedparser
import requests
import yaml
from bs4 import BeautifulSoup

from notifiers import notify_all, save_markdown

ROOT = Path(__file__).resolve().parent
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": UA, "Accept": "application/rss+xml, application/xml, text/html, */*"})


def load_config(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def http_get(url: str, timeout: int, headers: dict | None = None) -> requests.Response:
    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            resp = SESSION.get(url, timeout=timeout, headers=headers)
            if resp.status_code == 429 and attempt < 2:
                time.sleep(2 + attempt * 3)
                continue
            resp.raise_for_status()
            return resp
        except Exception as exc:
            last_exc = exc
            if attempt < 2:
                time.sleep(1.5 + attempt)
    raise RuntimeError(str(last_exc))


def parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    value = value.strip()
    try:
        dt = parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        pass
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def clean_text(value: str | None, limit: int = 280) -> str:
    if not value:
        return ""
    text = BeautifulSoup(value, "html.parser").get_text(" ", strip=True)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def normalize_url(url: str) -> str:
    parsed = urlparse(url.strip())
    query = "&".join(
        part for part in parsed.query.split("&") if part and not part.lower().startswith(("utm_", "fbclid", "gclid"))
    )
    return urlunparse((parsed.scheme, parsed.netloc.lower(), parsed.path.rstrip("/"), "", query, ""))


def keyword_hit(text: str, keywords: list[str] | None) -> bool:
    if not keywords:
        return True
    low = text.lower()
    return any(k.lower() in low for k in keywords)


def in_window(published: datetime | None, cutoff: datetime, date_only: bool = False) -> bool:
    if published is None:
        return True
    if date_only:
        return published.date() >= cutoff.date()
    return published >= cutoff


def google_news_url(source: dict) -> str:
    query = quote_plus(source["query"])
    hl = source.get("hl", "zh-CN")
    gl = source.get("gl", "CN")
    ceid = source.get("ceid", "CN:zh-Hans")
    return f"https://news.google.com/rss/search?q={query}&hl={hl}&gl={gl}&ceid={ceid}"


def parse_feed(content: bytes, source_name: str, theme: str) -> list[dict]:
    parsed = feedparser.parse(content)
    items = []
    for entry in parsed.entries:
        title = clean_text(entry.get("title"), 220)
        link = (entry.get("link") or "").strip()
        if not title or not link:
            continue
        published = None
        for key in ("published", "updated"):
            published = parse_datetime(entry.get(key))
            if published:
                break
        if published is None and entry.get("published_parsed"):
            published = datetime(*entry.published_parsed[:6], tzinfo=timezone.utc)
        summary = clean_text(entry.get("summary") or entry.get("description"), 320)
        items.append(
            {
                "theme": theme,
                "source": source_name,
                "title": title,
                "url": link,
                "published": published,
                "summary": summary,
                "date_only": False,
            }
        )
    return items


def parse_ucard_month(html: str, page_url: str, source_name: str, theme: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    items = []
    for li in soup.select("ul.rp-month-list > li"):
        time_el = li.find("time")
        title_el = li.select_one(".rp-month-title")
        note_el = li.select_one(".rp-month-note")
        title = clean_text(title_el.get_text(" ", strip=True) if title_el else "", 220)
        if not title:
            continue
        date_raw = time_el.get("datetime") if time_el else ""
        published = parse_datetime(date_raw) if date_raw else None
        links = []
        for a in li.select("a[href]"):
            href = urljoin(page_url, a["href"])
            if href.startswith("http"):
                links.append(href)
        url = links[-1] if links else page_url
        # 优先使用条目里的外部官方来源；没有则回到该卡资料页或月度汇总页。
        external = [u for u in links if "ucard.observer" not in urlparse(u).netloc]
        if external:
            url = external[0]
        elif links:
            url = links[0]
        items.append(
            {
                "theme": theme,
                "source": source_name,
                "title": title,
                "url": url,
                "published": published,
                "summary": clean_text(note_el.get_text(" ", strip=True) if note_el else "", 320),
                "date_only": True,
            }
        )
    return items


def decode_html(resp: requests.Response) -> str:
    # 部分站点未声明 charset，requests 会误判为 ISO-8859-1，导致中文乱码。
    return resp.content.decode("utf-8", errors="replace")


def fetch_ucard_updates(source: dict, theme: str, timeout: int) -> list[dict]:
    index_url = source["url"]
    index_html = decode_html(http_get(index_url, timeout))
    months = []
    for href in re.findall(r'href="(/updates/\d{4}-\d{2}/)"', index_html):
        if href not in months:
            months.append(href)
    if not months:
        now = datetime.now(timezone.utc)
        months = [f"/updates/{now:%Y-%m}/"]
    items = []
    for href in months[:2]:
        page_url = urljoin(index_url, href)
        html = decode_html(http_get(page_url, timeout))
        items.extend(parse_ucard_month(html, page_url, source["name"], theme))
    return items


def fetch_web(source: dict, theme: str, timeout: int) -> list[dict]:
    html = decode_html(http_get(source["url"], timeout))
    soup = BeautifulSoup(html, "html.parser")
    items = []
    for a in soup.select("a[href]"):
        title = clean_text(a.get_text(" ", strip=True), 180)
        href = urljoin(source["url"], a["href"])
        if len(title) < 8 or not href.startswith("http"):
            continue
        items.append(
            {
                "theme": theme,
                "source": source["name"],
                "title": title,
                "url": href,
                "published": None,
                "summary": "",
                "date_only": False,
            }
        )
        if len(items) >= 30:
            break
    return items


def fetch_source(source: dict, theme: str, timeout: int) -> list[dict]:
    kind = source.get("type", "rss")
    if kind == "ucard_updates":
        return fetch_ucard_updates(source, theme, timeout)
    if kind == "web":
        return fetch_web(source, theme, timeout)
    url = google_news_url(source) if kind == "google_news" else source["url"]
    resp = http_get(url, timeout)
    return parse_feed(resp.content, source["name"], theme)


def fetch_rsshub(config: dict, timeout: int) -> tuple[list[dict], list[dict]]:
    base = os.environ.get("RSSHUB_BASE_URL", "").strip().rstrip("/")
    stats = []
    items = []
    accounts = config.get("rsshub_accounts") or []
    if not base:
        for acc in accounts:
            stats.append({"theme": acc.get("theme", ""), "name": acc.get("name") or acc.get("handle"), "status": "skipped", "fetched": 0, "kept": 0, "note": "未设置 RSSHUB_BASE_URL"})
        return items, stats
    for acc in accounts:
        name = acc.get("name") or f"X · {acc.get('handle')}"
        url = f"{base}/twitter/user/{acc['handle']}"
        try:
            got = parse_feed(http_get(url, timeout).content, name, acc.get("theme", ""))
            items.extend(got)
            stats.append({"theme": acc.get("theme", ""), "name": name, "status": "ok", "fetched": len(got), "kept": 0, "note": ""})
        except Exception as exc:
            stats.append({"theme": acc.get("theme", ""), "name": name, "status": "error", "fetched": 0, "kept": 0, "note": str(exc)[:160]})
    return items, stats


def search_enabled() -> str | None:
    if os.environ.get("TAVILY_API_KEY", "").strip():
        return "tavily"
    if os.environ.get("BRAVE_API_KEY", "").strip():
        return "brave"
    return None


def fetch_search(config: dict, timeout: int) -> tuple[list[dict], list[dict]]:
    provider = search_enabled()
    queries = config.get("search_queries") or []
    stats = []
    items = []
    if not provider:
        for q in queries:
            stats.append({"theme": q.get("theme", ""), "name": f"搜索 · {q['query']}", "status": "skipped", "fetched": 0, "kept": 0, "note": "未设置 TAVILY_API_KEY / BRAVE_API_KEY"})
        return items, stats
    for q in queries:
        name = f"{provider} · {q['query']}"
        try:
            got = []
            if provider == "tavily":
                resp = SESSION.post(
                    "https://api.tavily.com/search",
                    json={"api_key": os.environ["TAVILY_API_KEY"].strip(), "query": q["query"], "max_results": 6, "days": 3},
                    timeout=timeout,
                )
                resp.raise_for_status()
                for row in resp.json().get("results", []):
                    if row.get("title") and row.get("url"):
                        got.append({"theme": q["theme"], "source": name, "title": clean_text(row["title"], 220), "url": row["url"], "published": parse_datetime(row.get("published_date")), "summary": clean_text(row.get("content"), 320), "date_only": False})
            else:
                resp = SESSION.get(
                    "https://api.search.brave.com/res/v1/web/search",
                    params={"q": q["query"], "count": 6, "freshness": "pw"},
                    headers={"X-Subscription-Token": os.environ["BRAVE_API_KEY"].strip(), "Accept": "application/json"},
                    timeout=timeout,
                )
                resp.raise_for_status()
                for row in (resp.json().get("web") or {}).get("results", []):
                    if row.get("title") and row.get("url"):
                        got.append({"theme": q["theme"], "source": name, "title": clean_text(row["title"], 220), "url": row["url"], "published": parse_datetime(row.get("page_age") or row.get("age")), "summary": clean_text(row.get("description"), 320), "date_only": False})
            items.extend(got)
            stats.append({"theme": q["theme"], "name": name, "status": "ok", "fetched": len(got), "kept": 0, "note": ""})
        except Exception as exc:
            stats.append({"theme": q["theme"], "name": name, "status": "error", "fetched": 0, "kept": 0, "note": str(exc)[:160]})
    return items, stats


def filter_items(items: list[dict], source: dict, cutoff: datetime, default_max: int) -> list[dict]:
    kept = []
    keywords = source.get("keywords")
    for item in items:
        blob = item["title"]
        if not keyword_hit(blob, keywords):
            continue
        if keyword_hit(blob, source.get("exclude_keywords")) and source.get("exclude_keywords"):
            continue
        if not in_window(item.get("published"), cutoff, item.get("date_only", False)):
            continue
        published = item.get("published")
        if published and published > datetime.now(timezone.utc) + timedelta(hours=36):
            continue
        if "/event-info/" in item.get("url", ""):
            continue
        kept.append(item)
    kept.sort(key=lambda x: x.get("published") or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    limit = int(source.get("max_items") or default_max)
    return kept[:limit]


def dedupe(items: list[dict]) -> list[dict]:
    seen_url = set()
    seen_title = set()
    out = []
    for item in items:
        url_key = normalize_url(item["url"])
        title_key = re.sub(r"\W+", "", item["title"].lower())[:80]
        if url_key in seen_url or (title_key and title_key in seen_title):
            continue
        seen_url.add(url_key)
        if title_key:
            seen_title.add(title_key)
        out.append(item)
    return out


def collect(config: dict, lookback_hours: int) -> tuple[list[dict], list[dict]]:
    timeout = int(config.get("request_timeout_seconds") or 25)
    default_max = int(config.get("max_items_per_source") or 8)
    cutoff = datetime.now(timezone.utc) - timedelta(hours=lookback_hours)
    stats: list[dict] = []
    selected: list[dict] = []

    for theme in config.get("themes") or []:
        theme_id = theme["id"]
        for source in theme.get("sources") or []:
            row = {"theme": theme_id, "name": source["name"], "status": "ok", "fetched": 0, "kept": 0, "note": ""}
            try:
                fetched = fetch_source(source, theme_id, timeout)
                kept = filter_items(fetched, source, cutoff, default_max)
                row["fetched"] = len(fetched)
                row["kept"] = len(kept)
                if len(fetched) == 0:
                    row["status"] = "empty"
                    row["note"] = "返回 0 条"
                selected.extend(kept)
            except Exception as exc:
                row["status"] = "error"
                row["note"] = str(exc)[:180]
            stats.append(row)

    extra_items, extra_stats = fetch_rsshub(config, timeout)
    search_items, search_stats = fetch_search(config, timeout)
    for item_group, stat_group, label_source in (
        (extra_items, extra_stats, {}),
        (search_items, search_stats, {}),
    ):
        by_name: dict[str, list[dict]] = {}
        for item in item_group:
            by_name.setdefault(item["source"], []).append(item)
        for row in stat_group:
            if row["status"] == "ok":
                group = by_name.get(row["name"], [])
                # RSSHub 统计名与 source 名一致；搜索统计名也一致。
                kept = filter_items(group, {}, cutoff, default_max)
                row["kept"] = len(kept)
                selected.extend(kept)
        stats.extend(stat_group)

    selected = dedupe(selected)
    total_cap = int(config.get("max_items_total") or 140)
    return selected[:total_cap], stats


def theme_names(config: dict) -> dict[str, str]:
    return {t["id"]: t["name"] for t in config.get("themes") or []}


def format_items_for_prompt(items: list[dict], names: dict[str, str]) -> str:
    lines = []
    for i, item in enumerate(items, 1):
        published = item["published"].strftime("%Y-%m-%d %H:%M UTC") if item.get("published") else "未知时间"
        theme = names.get(item["theme"], item["theme"])
        lines.append(
            f"{i}. [{theme}] {item['title']}\n"
            f"   来源: {item['source']} | 时间: {published}\n"
            f"   链接: {item['url']}\n"
            f"   摘要: {item.get('summary') or '（无摘要）'}"
        )
    return "\n".join(lines) if lines else "（时间窗口内没有抓到条目）"


def fallback_briefing(items: list[dict], config: dict, date_label: str, lookback_hours: int) -> str:
    names = theme_names(config)
    lines = [f"**云居民每日简报｜{date_label}**", f"覆盖过去约 {lookback_hours} 小时的公开动态。", ""]
    grouped: dict[str, list[dict]] = {}
    for item in items:
        grouped.setdefault(item["theme"], []).append(item)
    index = 1
    for theme in config.get("themes") or []:
        bucket = grouped.get(theme["id"], [])
        if not theme.get("core", True) and not bucket:
            continue
        suffix = "" if theme.get("core", True) else "（加餐）"
        lines.append(f"**{index}. {theme['name']}{suffix}**")
        index += 1
        if not bucket:
            lines.append("- 过去窗口内未见值得关注的新动态。")
        else:
            for item in bucket[:8]:
                lines.append(f"- **{item['title']}**（{item['source']}）[{item['title']}]({item['url']})")
        lines.append("")
    lines.append("以上为公开来源自动摘录，具体规则以官方页面为准。")
    return "\n".join(lines)


def call_llm(prompt: str) -> str:
    api_key = os.environ.get("LLM_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("未设置 LLM_API_KEY")
    base = os.environ.get("LLM_BASE_URL", "https://api.deepseek.com").strip().rstrip("/")
    model = os.environ.get("LLM_MODEL", "deepseek-chat").strip() or "deepseek-chat"
    url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
    resp = SESSION.post(
        url,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={
            "model": model,
            "temperature": 0.2,
            "messages": [
                {"role": "system", "content": "你是严谨的简体中文简报编辑，只根据给定材料写作，绝不编造链接。"},
                {"role": "user", "content": prompt},
            ],
        },
        timeout=120,
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"LLM HTTP {resp.status_code}: {resp.text[:300]}")
    data = resp.json()
    content = data["choices"][0]["message"]["content"]
    if not content or not str(content).strip():
        raise RuntimeError("LLM 返回空内容")
    return str(content).strip()


def print_dry_run(items: list[dict], stats: list[dict], names: dict[str, str], lookback_hours: int) -> None:
    print(f"DRY RUN · 回看 {lookback_hours} 小时 · 去重后保留 {len(items)} 条")
    print("-" * 72)
    print(f"{'状态':<8} {'抓取':>4} {'保留':>4}  来源")
    problems = []
    for row in stats:
        print(f"{row['status']:<8} {row['fetched']:>4} {row['kept']:>4}  [{names.get(row['theme'], row['theme'])}] {row['name']}" + (f"  ({row['note']})" if row.get("note") else ""))
        if row["status"] in {"error", "empty"}:
            problems.append(row)
    print("-" * 72)
    by_theme: dict[str, int] = {}
    for item in items:
        by_theme[item["theme"]] = by_theme.get(item["theme"], 0) + 1
    print("各板块保留条数：")
    for theme_id, name in names.items():
        print(f"  {name}: {by_theme.get(theme_id, 0)}")
    print("-" * 72)
    print("保留条目摘要：")
    for item in items:
        published = item["published"].strftime("%Y-%m-%d") if item.get("published") else "未知"
        print(f"- [{names.get(item['theme'], item['theme'])}] {published} | {item['title'][:90]}")
        print(f"  {item['url']}")
    if problems:
        print("-" * 72)
        print(f"异常或空来源：{len(problems)}")
        for row in problems:
            print(f"  {row['status']}: {row['name']} {row.get('note', '')}")


def main() -> int:
    parser = argparse.ArgumentParser(description="云居民每日简报")
    parser.add_argument("--dry-run", action="store_true", help="只抓取并打印统计，不调用大模型、不发送通知")
    parser.add_argument("--config", default=str(ROOT / "sources.yaml"))
    parser.add_argument("--hours", type=int, default=0, help="覆盖 sources.yaml 的 lookback_hours")
    args = parser.parse_args()

    config = load_config(Path(args.config))
    lookback = args.hours or int(config.get("lookback_hours") or 48)
    names = theme_names(config)
    items, stats = collect(config, lookback)

    if args.dry_run:
        print_dry_run(items, stats, names, lookback)
        bad = [s for s in stats if s["status"] in {"error", "empty"}]
        return 1 if bad else 0

    now_cn = datetime.now(timezone(timedelta(hours=8)))
    date_label = now_cn.strftime("%Y年%m月%d日")
    stamp = now_cn.strftime("%Y-%m-%d")
    template = (ROOT / "prompt_template.txt").read_text(encoding="utf-8")
    prompt = (
        template.replace("{{DATE}}", date_label)
        .replace("{{LOOKBACK_HOURS}}", str(lookback))
        .replace("{{ITEMS}}", format_items_for_prompt(items, names))
    )
    try:
        markdown = call_llm(prompt)
    except Exception as exc:
        print(f"大模型调用失败，改用条目摘录：{exc}", file=sys.stderr)
        markdown = fallback_briefing(items, config, date_label, lookback)

    path = save_markdown(markdown + "\n", stamp)
    print(f"已保存 {path}")
    results = notify_all(markdown, f"云居民每日简报｜{date_label}")
    for name, status in results.items():
        print(f"通知 {name}: {status}")
    if all(status == "skip" for status in results.values()):
        print("未配置推送渠道。可在 GitHub Actions 运行摘要或 output/latest.md 查看简报。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
