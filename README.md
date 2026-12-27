# 云居民每日简报

这是一个轻量脚本，用来每天自动整理一份**适合中国大陆云居民**的海外金融与通信简报，覆盖：

1. **美卡**：ITIN / 云居民申卡、开卡奖励、转点加赠、发卡行政策
2. **U 卡**：停服清退、费率返现、KYC 门槛（重点看 [U卡观察](https://ucard.observer/updates/)）
3. **英卡**：英国银行、转户奖励、数字银行动态
4. **跨境中转资金与汇款平台**：TransferGo、万里汇（WorldFirst）、Wise、PayPal、Remitly、Payoneer 等
5. **eSIM / 海外号码**：大陆漫游、保号、接收海外验证码
6. **日本金融体系**（加餐）：ANA Pay、日本支付与日元通道
7. **盈透 IBKR 与嘉信 Schwab**（加餐）：开户、出入金、借记卡与政策动态

脚本会抓取过去约 48 小时的公开 RSS、网页和 Google News，去重后交给任意 **OpenAI 兼容**的大模型，按已确认的简报格式写成简体中文，并为每条保留可点击的原文链接。

默认不依赖付费搜索。Google News RSS 免费、不需要 API Key，在 GitHub Actions 上可以直接用。如果另外配置了 `RSSHUB_BASE_URL`、`TAVILY_API_KEY` 或 `BRAVE_API_KEY`，还可以补充关注的 X 博主和中文实测帖。

## 费用大概多少

- **GitHub Actions**：公开仓库的定时任务通常不收费；私有仓库也有免费分钟数。这个脚本每次只跑一两分钟。
- **大模型**：推荐 DeepSeek。每天一份简报通常大约 **0.01 美元或更低**。也可以用 Gemini、硅基流动等 OpenAI 兼容接口，部分有免费额度。
- **推送**：Telegram、邮件、飞书、Bark 都可以不填。不填时，简报仍会保存在 GitHub Actions 的运行摘要和产物 `output/latest.md` 里。

## 5 分钟放到 GitHub

1. 使用仓库 [`maodouai/xcloud-resident-briefing`](https://github.com/maodouai/xcloud-resident-briefing)。
2. 确认仓库里已有全部文件。注意要包含隐藏目录 `.github/workflows/`。
3. 打开仓库 **Settings → Secrets and variables → Actions → New repository secret**，至少添加：
   - `LLM_API_KEY`：你的大模型 API Key
   - `LLM_BASE_URL`：例如 `https://api.deepseek.com`
   - `LLM_MODEL`：例如 `deepseek-chat`
4. 如果想推送到手机或邮箱，再按需添加：
   - Telegram：`TELEGRAM_BOT_TOKEN`、`TELEGRAM_CHAT_ID`
   - 邮件：`SMTP_HOST`、`SMTP_PORT`、`SMTP_USER`、`SMTP_PASS`、`EMAIL_TO`
   - 飞书：`FEISHU_WEBHOOK_URL`
   - Bark：`BARK_URL`，例如 `https://api.day.app/你的Key`
5. 打开仓库 **Actions** 页面，选择 **云居民每日简报**，点 **Run workflow** 手动跑一次。
6. 跑完后打开这次运行记录：
   - 页面下方的 Summary 里能直接看到简报
   - Artifacts 里可以下载 `daily-briefing`（即 `output/latest.md`）

如果没有配置任何推送渠道，这一步就已经能每天看到简报。

## 推送时间：美西早上 7 点或北京时间早上 7 点

GitHub 的 cron 使用 **UTC**。

当前设置在 `.github/workflows/daily-briefing.yml`：

```yaml
- cron: '0 15 * * *'
```

- `15:00 UTC` = 美西冬令时 **PST（UTC-8）早上 7:00**
- 美国夏令时 PDT（UTC-7）期间，同一设置会变成早上 8:00

如果要改成**北京时间每天早上 7:00**（UTC+8，没有夏令时），改成：

```yaml
- cron: '0 23 * * *'
```

GitHub 定时任务有时会延迟几分钟到十几分钟，这是平台本身的调度延迟。

## 怎么改数据源

编辑 `sources.yaml`：

- 每个主题下面是 `sources` 列表。
- `type: rss` 填公开 RSS 地址。
- `type: google_news` 填搜索词 `query`，以及语言地区 `hl` / `gl` / `ceid`。
- `type: ucard_updates` 会自动打开 U卡观察的更新索引，读取最新月份的变更记录。
- `keywords` 只保留标题命中这些词的条目；`exclude_keywords` 用来丢掉明显无关的标题。
- `lookback_hours` 默认 48，可改成 24。

### 添加想关注的 X 博主

在 `sources.yaml` 底部的 `rsshub_accounts` 里增加：

```yaml
rsshub_accounts:
  - handle: imLetITFly
    theme: us_card
    name: X · imLetITFly
```

`theme` 可用：`us_card`、`u_card`、`uk_card`、`remittance`、`esim`、`japan`、`brokers`。

然后在 GitHub Secrets 里添加 `RSSHUB_BASE_URL`，指向一个可用的 RSSHub 地址。公共 RSSHub 经常不稳定，建议自建。不填这个 Secret 时，脚本会跳过 X 博主，其余免费源照常工作。

### 补充搜索

在 `search_queries` 里改关键词。配置 `TAVILY_API_KEY` 或 `BRAVE_API_KEY` 后才会执行。两者都不填时自动跳过。

## 本地试跑

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 只抓取真实来源并打印统计，不需要大模型 Key，也不会发送通知
python daily_briefing.py --dry-run

# 正式生成简报。需要 LLM_API_KEY。
# 如果没有 Key 或模型调用失败，会退回为按板块列出的原文摘录，仍然带链接。
python daily_briefing.py
```

本地密钥可以参考 `.env.example`。脚本本身读取的是环境变量，不会自动加载 `.env` 文件。

## 文件说明

| 文件 | 作用 |
| --- | --- |
| `daily_briefing.py` | 主程序：抓取、筛选、调用大模型、保存结果 |
| `sources.yaml` | 数据源和关键词，日常主要改这个 |
| `prompt_template.txt` | 简报写作要求与版式 |
| `notifiers.py` | Telegram、邮件、飞书、Bark，以及保存 Markdown |
| `.github/workflows/daily-briefing.yml` | 每天定时运行，也可手动触发 |
| `.env.example` | 各家大模型和推送渠道的配置示例 |
| `requirements.txt` | 依赖 |

## 说明

- 简报内容来自公开来源，具体费率、开户条件和截止日期以各平台官方页面为准。
- 大模型被要求只使用抓取到的链接，不编造链接或数字；但仍建议点开原文核对关键日期。
- Google News 链接是 Google 的跳转链接，点击后会进入原文。
- 仓库地址：https://github.com/maodouai/xcloud-resident-briefing
