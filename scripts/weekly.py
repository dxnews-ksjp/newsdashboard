"""毎週月曜に「先週の物流DX・AIの動き」と「倉庫業で使えそうなヒント」のまとめページを作るスクリプト。

使い方:  python scripts/weekly.py
・topics.toml の [weekly] で指定したタブのトピックについて、直近7日間の記事見出しを集め、
  Claude（生成AI）にまとめてもらいます。
・作ったページは public/weekly.html（最新）と public/weekly/日付.html（過去分の保管）です。
・実行するのは「日本時間で月曜日」のときだけです（環境変数 WEEKLY_FORCE=true なら曜日に関係なく実行）。
・APIキー（環境変数 ANTHROPIC_API_KEY）がない／AIの呼び出しに失敗したときは、
  何もせずに終わります（毎日のニュース更新は止めません）。
"""

import html
import json
import os
import sys
from datetime import datetime, timedelta

from build import JST, OUTPUT_DIR, fetch_rss, load_config, parse_items

MODEL = "claude-opus-5-5"
WEEKDAYS = "月火水木金土日"
ARCHIVE_DIR = OUTPUT_DIR / "weekly"

SYSTEM_PROMPT = """\
あなたはニュースサイト「今朝のニュース」のマスコットキャラクターで、帽子をかぶった白い鳥の配達員です。
読者は、倉庫・港湾運送・国際輸送・不動産などを手がける会社で、DX推進やAI活用を担当している人です。

渡される「先週1週間のニュース見出し一覧」（番号付き）をもとに、週のまとめを作ってください。

作るもの：
・overview … 先週をひとことで表す、くだけた口調（「〜だよ！」）の1〜2文（60文字程度）
・topics … 先週の主な動きを3〜5個。似た見出しはまとめて1つの話題にする
    title は話題の短い見出し（20文字程度）、summary は2〜3文の説明（です・ます調）、
    refs はその話題の根拠になった見出しの番号（1〜4個）
・hints … 上の動きをふまえて「倉庫業ではこう使えそう」というヒントを1〜2個
    title は短い見出し、body は具体的な使い方を2〜3文（です・ます調）、refs は関係する見出しの番号

ルール：
・見出しにない事実や数字を付け足さない。見出しから読み取れることだけを書く
・ヒントは、入出庫・在庫管理・ピッキング・検品・配車・通関書類・港湾作業・事務作業など、
  倉庫・物流の現場や事務で実際に試せそうな形にする
・マークダウン、絵文字は使わない
"""

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "overview": {"type": "string"},
        "topics": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "summary": {"type": "string"},
                    "refs": {"type": "array", "items": {"type": "integer"}},
                },
                "required": ["title", "summary", "refs"],
                "additionalProperties": False,
            },
        },
        "hints": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "body": {"type": "string"},
                    "refs": {"type": "array", "items": {"type": "integer"}},
                },
                "required": ["title", "body", "refs"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["overview", "topics", "hints"],
    "additionalProperties": False,
}


def collect_articles(config, tab, start, per_topic):
    """指定タブのトピックについて、start 以降の記事を集める（同じ見出しは1つにまとめる）。"""
    articles, seen = [], set()
    for topic in config["topics"]:
        if topic.get("tab") != tab:
            continue
        try:
            items = parse_items(fetch_rss(topic["query"] + " when:7d"))
        except Exception as e:  # 1トピックの失敗で全体を止めない
            print(f"[週間][NG] {topic['name']}: {e}", file=sys.stderr)
            continue
        count = 0
        for item in items:
            if item["published"] and item["published"] < start:
                continue
            if item["title"] in seen:
                continue
            seen.add(item["title"])
            articles.append({**item, "topic": topic["name"]})
            count += 1
            if count >= per_topic:
                break
        print(f"[週間][OK] {topic['name']}: {count}件")
    return articles


def ask_claude(articles):
    """見出し一覧を Claude に渡し、まとめ（辞書）を受け取る。失敗したら None。"""
    try:
        import anthropic
    except ImportError:
        print("[週間] anthropic パッケージが見つからないため、作成をやめます", file=sys.stderr)
        return None

    lines = []
    for n, a in enumerate(articles, 1):
        date = a["published"].strftime("%m/%d") if a["published"] else "日付不明"
        lines.append(f"[{n}] ({a['topic']}) {a['title']} ／ {a['source']} {date}")

    client = anthropic.Anthropic()
    try:
        response = client.beta.messages.create(
            model=MODEL,
            max_tokens=16000,
            system=SYSTEM_PROMPT,
            output_config={
                "effort": "medium",
                "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA},
            },
            # 安全上の理由で断られた場合は、サーバー側で別のモデルが代わりに答える
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            messages=[{
                "role": "user",
                "content": "先週1週間のニュース見出しです。\n\n" + "\n".join(lines),
            }],
        )
    except anthropic.AuthenticationError:
        print("[週間] APIキーが正しくありません（Secrets の ANTHROPIC_API_KEY を確認してください）", file=sys.stderr)
        return None
    except anthropic.PermissionDeniedError:
        print("[週間] APIキーにこのモデルを使う権限がありません", file=sys.stderr)
        return None
    except anthropic.RateLimitError:
        print("[週間] 利用上限に達しました（クレジット残高や利用制限を確認してください）", file=sys.stderr)
        return None
    except anthropic.APIStatusError as e:
        print(f"[週間] APIエラー ({e.status_code}): {e.message}", file=sys.stderr)
        return None
    except anthropic.APIConnectionError:
        print("[週間] Claude に接続できませんでした", file=sys.stderr)
        return None

    if response.stop_reason == "refusal":
        print("[週間] まとめの作成を断られました", file=sys.stderr)
        return None
    if response.stop_reason == "max_tokens":
        print("[週間] まとめが長くなりすぎて途中で切れました", file=sys.stderr)
        return None
    text = "".join(b.text for b in response.content if b.type == "text")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        print("[週間] まとめの形式が正しくありませんでした", file=sys.stderr)
        return None


def render_refs(refs, articles):
    links = []
    for n in refs:
        if 1 <= n <= len(articles):
            a = articles[n - 1]
            date = a["published"].strftime("%m/%d") if a["published"] else ""
            links.append(
                f'<li><a href="{html.escape(a["link"])}" target="_blank" rel="noopener">'
                f'<span class="headline">{html.escape(a["title"])}</span>'
                f'<span class="meta"><span class="source">{html.escape(a["source"])}</span>'
                f"<time>{date}</time></span></a></li>"
            )
    return f'<ul class="news-list">{"".join(links)}</ul>' if links else ""


def fmt_day(d):
    return f"{d.month}/{d.day}({WEEKDAYS[d.weekday()]})"


def render_weekly_page(summary, articles, start, end, base, archive_dates, page_title):
    """まとめページの HTML。base は style.css などへのパス（"" か "../"）。"""
    period = f"{fmt_day(start)}〜{fmt_day(end)}"
    overview = html.escape(summary.get("overview", ""))

    topic_cards = "".join(
        '<section class="card weekly-card">'
        f'<h3 class="card-title">{html.escape(t["title"])}</h3>'
        f'<p class="weekly-text">{html.escape(t["summary"])}</p>'
        f'{render_refs(t["refs"], articles)}'
        "</section>"
        for t in summary.get("topics", [])
    )
    hint_cards = "".join(
        '<section class="card weekly-card hint-card">'
        f'<h3 class="card-title">{html.escape(h["title"])}</h3>'
        f'<p class="weekly-text">{html.escape(h["body"])}</p>'
        + (f'<p class="refs-label">きっかけになった記事</p>{render_refs(h["refs"], articles)}' if h["refs"] else "")
        + "</section>"
        for h in summary.get("hints", [])
    )
    archive_links = "".join(
        f'<li><a href="{base}weekly/{d}.html">{d.replace("-", "/")} 号</a></li>'
        for d in archive_dates
    )
    return f"""<!doctype html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(page_title)}</title>
<link rel="stylesheet" href="{base}style.css">
</head>
<body>
<header class="site-header">
  <a class="nav-link back-link" href="{base}index.html">‹ 今朝のニュース一覧に戻る</a>
  <div class="inner">
    <div class="header-top">
      <div class="titles">
        <h1>{html.escape(page_title)}</h1>
      </div>
    </div>
    <div class="brand">
      <img class="character" src="{base}character.png" alt="" width="286" height="281">
      <div class="bubble"><span class="bubble-label">AIによるまとめ（{period}）</span><p>{overview}</p></div>
    </div>
  </div>
</header>
<main class="weekly">
  <h2 class="section-title">先週の主な動き</h2>
  <div class="weekly-grid">{topic_cards}</div>
  <h2 class="section-title hint-title">倉庫業ではこう使えそう！</h2>
  <div class="weekly-grid">{hint_cards}</div>
  <details class="card archive">
    <summary>過去のまとめ</summary>
    <ul>{archive_links}</ul>
  </details>
</main>
<footer class="site-footer">AI（Claude）がニュース見出しをもとに作成したまとめです。内容は元の記事でご確認ください。／ 出典：Googleニュース</footer>
</body>
</html>
"""


def main():
    config = load_config()
    weekly = config.get("weekly", {})
    tab = weekly.get("tab", "AI・DX")
    page_title = weekly.get("title", "先週の物流DX・AIまとめ")
    per_topic = int(weekly.get("per_topic", 12))

    now = datetime.now(JST)
    force = os.environ.get("WEEKLY_FORCE", "").lower() == "true"
    if not force and now.weekday() != 0:
        print(f"[週間] 今日は{WEEKDAYS[now.weekday()]}曜日なので、週間まとめは作りません（月曜日に作ります）")
        return
    archive_file = ARCHIVE_DIR / f"{now:%Y-%m-%d}.html"
    if archive_file.exists() and not force:
        print("[週間] 今週のまとめは作成済みです")
        return
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("[週間] ANTHROPIC_API_KEY が未設定のため、週間まとめは作りません")
        return

    # 先週（実行日の前日までの7日間）
    end_day = (now - timedelta(days=1)).date()
    start_day = end_day - timedelta(days=6)
    start = datetime.combine(start_day, datetime.min.time(), tzinfo=JST)

    articles = collect_articles(config, tab, start, per_topic)
    if not articles:
        print("[週間] 記事が見つからなかったため、週間まとめは作りません", file=sys.stderr)
        return
    print(f"[週間] {len(articles)}件の見出しを Claude に渡します")

    summary = ask_claude(articles)
    if not summary:
        return

    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    archive_file.touch()  # 一覧に今回の分も入れるため、先にファイルを作っておく
    archive_dates = sorted((p.stem for p in ARCHIVE_DIR.glob("*.html")), reverse=True)
    args = (summary, articles, start_day, end_day)
    archive_file.write_text(render_weekly_page(*args, "../", archive_dates, page_title), encoding="utf-8")
    (OUTPUT_DIR / "weekly.html").write_text(render_weekly_page(*args, "", archive_dates, page_title), encoding="utf-8")
    print(f"[週間] {OUTPUT_DIR / 'weekly.html'} を作成しました")


if __name__ == "__main__":
    main()
