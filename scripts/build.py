"""GoogleニュースのRSSからトピックごとの見出しを集め、public/index.html を作るスクリプト。

使い方:  python scripts/build.py
Python 3.11 以上で動きます（追加のインストールは不要です）。
"""

import html
import shutil
import sys
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE = ROOT / "topics.toml"
TEMPLATE_DIR = ROOT / "templates"
OUTPUT_DIR = ROOT / "public"

# topics.toml に greeting がないときに吹き出しへ表示する文
DEFAULT_GREETING = "おはよう！今朝のニュースを届けに来たよ！気になる記事をチェックしてね！"

JST = timezone(timedelta(hours=9))
RSS_URL = "https://news.google.com/rss/search?q={query}&hl=ja&gl=JP&ceid=JP:ja"
USER_AGENT = "Mozilla/5.0 (compatible; newsdashboard/1.0)"


def load_config():
    with open(CONFIG_FILE, "rb") as f:
        config = tomllib.load(f)
    if not config.get("topics"):
        sys.exit("topics.toml に [[topics]] が1つもありません。")
    return config


# Googleニュースが一時的に混み合っている（503など）ときに、待ってからやり直す間隔（秒）
RETRY_WAITS = [10, 30, 60]


def fetch_rss(query):
    url = RSS_URL.format(query=urllib.parse.quote(query))
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    time.sleep(1)  # 続けて取りに行きすぎないよう、1件ごとに少し間をあける
    for wait in RETRY_WAITS + [None]:
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.read()
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as e:
            # 404 など、やり直しても変わらないエラーはそのまま失敗にする
            retryable = not isinstance(e, urllib.error.HTTPError) or e.code in (429, 500, 502, 503, 504)
            if wait is None or not retryable:
                raise
            print(f"[再試行] {query}: {e}（{wait}秒後にもう一度試します）", file=sys.stderr)
            time.sleep(wait)


def parse_items(xml_bytes):
    """RSSの<item>を {title, source, link, published} の辞書のリストにする。"""
    items = []
    for item in ET.fromstring(xml_bytes).iter("item"):
        title = (item.findtext("title") or "").strip()
        source = (item.findtext("source") or "").strip()
        # Googleニュースの見出しは「見出し - 配信元」の形なので、末尾の配信元を取り除く
        if source and title.endswith(f" - {source}"):
            title = title[: -len(f" - {source}")]
        try:
            published = parsedate_to_datetime(item.findtext("pubDate")).astimezone(JST)
        except (TypeError, ValueError):
            published = None
        items.append({
            "title": title,
            "source": source,
            "link": (item.findtext("link") or "").strip(),
            "published": published,
        })
    oldest = datetime.min.replace(tzinfo=JST)
    items.sort(key=lambda i: i["published"] or oldest, reverse=True)
    return items


def render_item(item):
    date = item["published"].strftime("%m/%d %H:%M") if item["published"] else ""
    return (
        "<li>"
        f'<a href="{html.escape(item["link"])}" target="_blank" rel="noopener">'
        f'<span class="headline">{html.escape(item["title"])}</span>'
        f'<span class="meta"><span class="source">{html.escape(item["source"])}</span>'
        f'<time>{date}</time></span>'
        "</a></li>"
    )


def render_card(topic, items, error, show_items):
    name = html.escape(topic["name"])
    search_url = html.escape(
        "https://news.google.com/search?q="
        + urllib.parse.quote(topic["query"])
        + "&hl=ja&gl=JP&ceid=JP:ja"
    )
    if error:
        body = '<p class="message">ニュースを取得できませんでした。次回の更新をお待ちください。</p>'
    elif not items:
        body = '<p class="message">該当するニュースがありません。</p>'
    else:
        shown, hidden = items[:show_items], items[show_items:]
        body = '<ul class="news-list">' + "".join(map(render_item, shown)) + "</ul>"
        # 残りの記事は「続きを表示」をタップすると開く（JavaScript不要の<details>を使用）
        if hidden:
            body += (
                '<details class="rest">'
                f"<summary>続きを表示（{len(hidden)}件）</summary>"
                '<ul class="news-list">' + "".join(map(render_item, hidden)) + "</ul>"
                "</details>"
            )
    return (
        '<section class="card">'
        f'<h2 class="card-title">{name}</h2>'
        f"{body}"
        f'<a class="more" href="{search_url}" target="_blank" rel="noopener">もっと見る ›</a>'
        "</section>"
    )


# 選ばれているタブの見た目：上側に内側の影を入れて、ボタンが沈み込んだように見せる
ACTIVE_TAB_STYLE = (
    "background: linear-gradient(180deg, color-mix(in srgb, var(--tab-color) 80%, #2a2f36) 0%, var(--tab-color) 100%); color: var(--tab-ink); "
    "box-shadow: inset 0 3px 7px rgba(0, 0, 0, 0.38), inset 0 1px 2px rgba(0, 0, 0, 0.3); "
    "transform: translateY(1px);"
)


def render_tabs(tabs, cards_by_tab, top_html=""):
    """タブ切り替え部分を作る。JavaScriptを使わず、ラジオボタン＋CSSで切り替える。"""
    if not tabs:  # タブ設定がない場合は従来どおり全カードを1画面に並べる
        cards = [c for group in cards_by_tab.values() for c in group]
        return f'<main class="grid">\n{chr(10).join(cards)}\n</main>'

    radios, labels, panels, rules = [], [], [], []
    for i, tab in enumerate(tabs):
        tab_id = f"tab{i}"
        name = html.escape(tab["name"])
        color = html.escape(tab.get("color", "#005b99"))
        checked = " checked" if i == 0 else ""  # いちばん左のタブを最初に表示
        radios.append(f'<input type="radio" name="tabs" id="{tab_id}" class="tab-radio"{checked}>')
        labels.append(f'<label for="{tab_id}" class="tab" style="--tab-color: {color}">{name}</label>')
        cards = cards_by_tab.get(tab["name"], [])
        body = chr(10).join(cards) or '<p class="message">このタブにはトピックがありません。</p>'
        panels.append(f'<main class="grid panel" id="panel-{tab_id}">\n{body}\n</main>')
        rules.append(f"#{tab_id}:checked ~ #panel-{tab_id} {{ display: grid; }}")
        # 選ばれているタブは「押し込まれた」見た目にする（スキューモーフィズム）
        rules.append(f"#{tab_id}:checked ~ .tab-bar label[for={tab_id}] {{ {ACTIVE_TAB_STYLE} }}")
        rules.append(f"#{tab_id}:focus-visible ~ .tab-bar label[for={tab_id}] {{ outline: 3px solid var(--tab-edge); outline-offset: 2px; }}")
    return (
        "<style>\n" + "\n".join(rules) + "\n</style>\n"
        + "\n".join(radios) + "\n"
        # top_html（AI要約ボタン）はタブと同じ台座の一番上に置く
        + '<nav class="tab-bar"><div class="inner">' + top_html + "".join(labels) + "</div></nav>\n"
        + "\n".join(panels)
    )


def render_page(title, subtitle, content, updated_at, greeting):
    title = html.escape(title)
    subtitle_html = f'\n        <p class="subtitle">{html.escape(subtitle)}</p>' if subtitle else ""
    greeting_html = "<br>".join(html.escape(line) for line in greeting.splitlines() if line.strip())
    return f"""<!doctype html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<link rel="stylesheet" href="style.css">
</head>
<body>
<header class="site-header">
  <div class="inner">
    <div class="header-top">
      <div class="titles">
        <h1>{title}</h1>{subtitle_html}
      </div>
      <p class="updated">最終更新：{updated_at.strftime("%Y/%m/%d %H:%M")}</p>
    </div>
    <div class="brand">
      <img class="character" src="character.png" alt="" width="286" height="281">
      <div class="bubble"><p>{greeting_html}</p></div>
    </div>
  </div>
</header>
{content}
<footer class="site-footer">出典：Googleニュース　／　毎朝7時ごろ自動更新</footer>
</body>
</html>
"""


def main():
    config = load_config()
    max_items = int(config.get("max_items", 10))
    show_items = int(config.get("show_items", max_items))
    tabs = config.get("tabs", [])
    tab_names = [t["name"] for t in tabs]
    cards_by_tab = {}
    failures = 0
    for topic in config["topics"]:
        items, error = [], False
        try:
            items = parse_items(fetch_rss(topic["query"]))[:max_items]
            print(f"[OK] {topic['name']}: {len(items)}件")
        except Exception as e:  # 1トピックの失敗でページ全体を止めない
            error = True
            failures += 1
            print(f"[NG] {topic['name']}: {e}", file=sys.stderr)
        # tab の指定がない・タブ名が見つからないトピックは、いちばん左のタブに表示する
        tab = topic.get("tab", "")
        if tab_names and tab not in tab_names:
            print(f"[注意] {topic['name']}: タブ「{tab}」が見つからないため「{tab_names[0]}」に表示します", file=sys.stderr)
            tab = tab_names[0]
        cards_by_tab.setdefault(tab, []).append(render_card(topic, items, error, show_items))

    if failures == len(config["topics"]):
        sys.exit("すべてのトピックで取得に失敗したため、ページを更新しませんでした。")

    OUTPUT_DIR.mkdir(exist_ok=True)
    # 週間まとめ（scripts/weekly.py が作るページ）があれば、タブの上にリンクボタンを出す
    weekly_link = (
        '<div class="tray-top"><a class="ai-link" href="weekly.html">過去1週間のニュースをAI要約 ›</a></div>'
        if (OUTPUT_DIR / "weekly.html").exists() else ""
    )
    page = render_page(
        config.get("title", "ニュースダッシュボード"),
        config.get("subtitle", ""),
        render_tabs(tabs, cards_by_tab, weekly_link),
        datetime.now(JST),
        config.get("greeting", DEFAULT_GREETING),
    )
    (OUTPUT_DIR / "index.html").write_text(page, encoding="utf-8")
    # デザイン用のファイル（style.css・キャラクター画像など）を公開フォルダへコピー
    for asset in TEMPLATE_DIR.iterdir():
        if asset.is_file():
            shutil.copy(asset, OUTPUT_DIR / asset.name)
    print(f"{OUTPUT_DIR / 'index.html'} を作成しました。")


if __name__ == "__main__":
    main()
