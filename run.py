"""一次完整的检查：查新公告 → 查 USCIS 用表 → 生成网页 → 存档。

本地运行：   python run.py
CI 运行：     python run.py --ci        （有新公告或用表变化时写出 data/changes.md 供开 Issue 用）
仅重建网页：  python run.py --rebuild   （不联网，改了 labels.yaml 或模板之后用）
手动导入：    python run.py --import <PDF 路径或网址> <YYYY-MM> [PDF 网址]
              （自动抓取失效时用。通知写进 data/outbox/，提交推送后由 GitHub 机器人开 Issue 发邮件）
"""

import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

import requests

import build
from scraper import (
    UA,
    TemporarilyUnavailable,
    discover_pdf_url,
    fetch_bulletin,
    fetch_uscis_charts,
    month_urls,
    murthy_published,
    parse_pdf,
)

# 通知里的顺序，与网页标签一致（scraper.CHARTS 是 PDF 里的顺序，不能动）
CHARTS = ("family_filing", "family_final", "employment_filing", "employment_final")

try:  # Windows 控制台默认 GBK，会把中文输出成乱码
    sys.stdout.reconfigure(encoding="utf-8")
except (AttributeError, OSError):
    pass

SITE_URL = "https://spinningdiver.github.io/visa-bulletin-tracker/"
NOTIFY_COUNTRIES = ("CN", "ALL")  # Issue 表格里列出的国家；员工通知只写第一个
CHART_CN = {"final": "裁定排期表", "filing": "递交排期表"}


def add_month(ym: str, n: int) -> str:
    y, m = map(int, ym.split("-"))
    y, m = divmod(y * 12 + m - 1 + n, 12)
    return f"{y}-{m + 1:02d}"


# ---------- 通知文案 ----------


def _moves(diff: dict, chart: str, country: str, labels: dict) -> list[str]:
    cats = labels["categories"]
    out = []
    for row, cells in diff[chart].items():
        x = cells.get(country)
        if x and x["move"]["kind"] in ("up", "down"):
            # 新值是 C／U 时，变化文字本身已说明去向，不再接「至 …」
            # EB-5 预留三项分化时 new 是逐项拼接的长串，变化文字里已点明是哪一项
            to = f"至 {x['new']}" if x["new"] not in build.SHOW and "／" not in x["new"] else ""
            out.append(f"{cats[row]['code']} {x['move']['text']}{to}")
    return out


def _uscis_sentence(ym: str, uscis: dict) -> str:
    d = uscis.get(ym) or {}
    if not ("family" in d and "employment" in d):
        return (
            f"USCIS 尚未公布 {build.month_cn(ym)}在境内递交 I-485 应使用哪张表，"
            "一般在排期发布后一周内公布，届时另行通知。"
        )
    if d["family"] == d["employment"]:
        return f"USCIS 规定 {build.month_cn(ym)}在境内递交 I-485，亲属类和职业类都使用{CHART_CN[d['family']]}。"
    return (
        f"USCIS 规定 {build.month_cn(ym)}在境内递交 I-485，亲属类使用{CHART_CN[d['family']]}，"
        f"职业类使用{CHART_CN[d['employment']]}。"
    )


def staff_notice(new: dict | None, diff: dict | None, uscis: dict, uscis_months: list[str], labels: dict) -> list[str]:
    """给员工的通知，可直接复制转发。结论先行、连贯叙述，不用小标题。"""
    body = ["Dear Team,", ""]

    if new:
        country = NOTIFY_COUNTRIES[0]
        parts = []
        for chart in CHARTS:
            moves = _moves(diff, chart, country, labels)
            name = labels["charts"][chart]
            parts.append(f"{name} {'、'.join(moves)}，其余不变" if moves else f"{name}全部不变")
        body.append(
            f"{build.month_cn(new['month'])}移民排期已公布。"
            f"{labels['countries'][country]}申请人的变化如下：{'；'.join(parts)}。"
        )
        body.append("")
        body.append(_uscis_sentence(new["month"], uscis))
    else:
        for ym in uscis_months:
            body.append(_uscis_sentence(ym, uscis))
        body.append("")
        body.append("指定使用递交排期表的月份，若某类别在裁定排期表上显示 C，或裁定排期表的截止日更晚，当月也可按裁定排期表递交。")

    body += [
        "",
        f"完整排期（含其他国家／地区）：{SITE_URL}",
        f"以国务院公告原文为准：{new['page']}" if new else "以 USCIS 官网为准：https://www.uscis.gov/visabulletininfo",
        "",
        "Best regards,",
        "Jay",
    ]
    return body


def write_changes_md(new: dict | None, prev: dict | None, uscis: dict, uscis_months: list[str]) -> None:
    """CI 用它作为 Issue 的标题与正文。第一行是标题。"""
    labels = build.load_labels()
    diff = build.compare(prev, new) if new else None

    if new:
        title = f"{build.month_cn(new['month'])}移民排期已公布"
    else:
        title = f"USCIS 公布 {'、'.join(build.month_cn(m) for m in uscis_months)} I-485 用表"

    lines = [title, ""]
    if new:
        lines += [f"与 {build.month_cn(prev['month'])}相比：", ""]
        for chart in CHARTS:
            lines += [f"**{labels['charts'][chart]}**", ""]
            lines += ["| 类别 | " + " | ".join(labels["countries"][c] for c in NOTIFY_COUNTRIES) + " |"]
            lines += ["|---" * (len(NOTIFY_COUNTRIES) + 1) + "|"]
            for row, cells in diff[chart].items():
                tds = []
                for c in NOTIFY_COUNTRIES:
                    x = cells[c]
                    moved = x["move"]["kind"] in ("up", "down")
                    tds.append(f"{build.show(x['new'])}（{x['move']['text']}）" if moved else build.show(x["new"]))
                lines.append(f"| {labels['categories'][row]['code']} | " + " | ".join(tds) + " |")
            lines.append("")

    lines += ["---", "", "### 转发给员工的通知（点右上角图标复制）", "", "```text"]
    lines += staff_notice(new, diff, uscis, uscis_months, labels)
    lines += ["```", "", f"网页已自动更新：{SITE_URL}"]
    if new:
        lines.append(f"公告原文：{new['page']}　PDF：{new['pdf']}")

    notice_path().write_text("\n".join(lines), encoding="utf-8", newline="\n")


def notice_path() -> Path:
    """通知写到哪：CI 里写 data/changes.md，由工作流当场开 Issue；
    本地手动导入时写进 data/outbox/，推送后由工作流以机器人身份开 Issue。
    本地直接用 gh 开的 Issue 作者是仓库主人本人，GitHub 不给本人发邮件。"""
    if "--import" in sys.argv:
        outbox = build.DATA / "outbox"
        outbox.mkdir(exist_ok=True)
        return outbox / f"{datetime.now():%Y%m%d-%H%M%S}.md"
    return build.DATA / "changes.md"


# ---------- 主流程 ----------


def rebuild_only() -> int:
    bulletins = build.load_bulletins()
    if not bulletins:
        print("还没有任何公告数据，请先运行 python run.py")
        return 1
    checked = build.load_json("last_checked.json", {}).get("checked_at", "")
    label = checked[:16].replace("T", " ") + " ET" if checked else "—"
    build.render(bulletins, build.load_json("uscis_charts.json", {}), label)
    print(f"已用现有数据重新生成网页（最新一期 {bulletins[-1]['month']}，未联网）")
    return 0


def main() -> int:
    if "--rebuild" in sys.argv:
        return rebuild_only()

    ci = "--ci" in sys.argv
    now = datetime.now(build.EASTERN)
    this_month = now.strftime("%Y-%m")
    session = requests.Session()

    # 1. 新公告：从已有的最新一期往后逐月试，直到 404（尚未发布）。
    #    首次运行从上个月开始回填，保证网页一上来就有两期可比。
    new_bulletins = []
    if "--import" in sys.argv:
        new_bulletins.append(import_pdf(sys.argv[sys.argv.index("--import") + 1 :], now))

    bulletins = build.load_bulletins()
    first_run = not bulletins
    last = build.load_json("last_checked.json", {})
    ym = add_month(bulletins[-1]["month"], 1) if bulletins else add_month(this_month, -1)
    while ym <= add_month(this_month, 1):
        print(f"查询 {ym} 公告 … ", end="", flush=True)
        try:
            b = fetch_bulletin(ym, session)  # 解析失败直接抛异常，让 CI 亮红，不发布错数据
        except TemporarilyUnavailable as exc:
            # 2026-11 起 GitHub 服务器一律 403。是否其实已发布，由第 2.5 步查第三方判断
            print(f"访问不到（{exc}）")
            break
        if b is None:
            print("尚未发布")
            break
        b["fetched_at"] = now.isoformat(timespec="seconds")
        build.save_bulletin(b)
        new_bulletins.append(b)
        print("已获取")
        ym = add_month(ym, 1)
    bulletins = build.load_bulletins()

    # 2. USCIS 指定用表。抓取失败不影响排期本身，沿用上次结果
    uscis = build.load_json("uscis_charts.json", {})
    uscis_changed = []
    try:
        fetched = fetch_uscis_charts(session)
        for m, d in sorted(fetched.items()):
            if uscis.get(m) != d:
                if not first_run and "family" in d and "employment" in d:
                    uscis_changed.append(m)
                uscis[m] = d
        build.save_json("uscis_charts.json", uscis)
        for m, d in sorted(fetched.items()):
            print(f"USCIS 用表 {m}：亲属 {d.get('family', '未公布')}，职业 {d.get('employment', '未公布')}")
    except Exception as exc:
        print(f"!! USCIS 用表抓取失败（沿用上次结果）：{type(exc).__name__}: {exc}"[:300])

    # 2.5 下一期没取到时，看第三方是否显示它其实已发布。GitHub 服务器被国务院网站
    #     拦截后，这是唯一的发现途径：发现了就开 Issue 提醒手动导入，每期只提醒一次
    latest = bulletins[-1]["month"] if bulletins else ""
    expected = add_month(latest, 1) if latest else this_month
    pending = None
    if expected <= add_month(this_month, 1):
        signals = []
        if murthy_published(expected, session):
            signals.append("Murthy Law 已发布该期解读")
        pdf_link = discover_pdf_url(expected, session)
        if pdf_link:
            signals.append("Fragomen 解读已给出官方 PDF 链接")
        d = uscis.get(expected) or {}
        if "family" in d and "employment" in d:
            signals.append("USCIS 已公布该月 I-485 用表")
        print(f"{expected} 第三方信号：{'；'.join(signals) or '无'}")
        if signals:
            pending = {"month": expected, "signals": signals, "pdf": pdf_link}

    # 3. 网页与存档
    build.render(bulletins, uscis, now.strftime("%Y-%m-%d %H:%M ET"))
    build.save_json(
        "last_checked.json",
        {
            # 每天都写，即使无变化 —— 保证仓库天天有提交，
            # 否则 GitHub 会在 60 天无活动后自动停用定时工作流
            "checked_at": now.isoformat(timespec="seconds"),
            "latest": bulletins[-1]["month"] if bulletins else None,
            "new": [b["month"] for b in new_bulletins],
            "pending": pending and pending["month"],
            # 已为哪一期发过「需手动导入」提醒，避免一天四次重复开 Issue
            "reminded": pending["month"] if pending else last.get("reminded"),
        },
    )

    # 4. 通知：新公告一期一条；只有用表变化时单独一条。首次回填不通知
    notify_new = None if first_run or not new_bulletins else new_bulletins[-1]
    if notify_new or uscis_changed:
        prev = next((b for b in reversed(bulletins) if b["month"] < notify_new["month"]), None) if notify_new else None
        history = build.load_json("history.json", [])
        history.insert(
            0,
            {"date": now.strftime("%Y-%m-%d"), "bulletin": notify_new and notify_new["month"], "uscis": uscis_changed},
        )
        build.save_json("history.json", history)
        if ci or "--import" in sys.argv:
            write_changes_md(notify_new, prev, uscis, [] if notify_new else uscis_changed)
        print(f"\n>> 有更新：{'新公告 ' + notify_new['month'] if notify_new else ''} {'USCIS 用表 ' + ','.join(uscis_changed) if uscis_changed else ''}")
    elif pending and pending["month"] != last.get("reminded"):
        if ci:
            write_reminder_md(pending)
        print(f"\n>> {pending['month']} 公告已发布但未能自动取得，已写出导入提醒")
    else:
        print("\n无更新。")

    # 5. 兜底告警：已到本月却连第三方信号都没有，说明发现机制本身失灵了。
    #    有信号时提醒 Issue 已经发过，不再用失败邮件重复打扰
    if (not bulletins or latest < this_month) and not pending:
        print(f"\n!! 已到 {this_month}，既没取到本月公告，第三方也没有发布信号。请检查抓取与检测逻辑。")
        return 1
    return 0


def write_reminder_md(p: dict) -> None:
    """「新公告已发布、需手动导入」提醒，CI 用它开 Issue。第一行是标题。"""
    _, page = month_urls(p["month"])
    lines = [
        f"{build.month_cn(p['month'])}排期已发布，需手动导入",
        "",
        "GitHub 的服务器被国务院网站拦截（403），无法自动下载官方 PDF，网页还停在上一期。"
        f"以下第三方信号显示 {build.month_cn(p['month'])}公告已经发布：",
        "",
        *[f"- {s}" for s in p["signals"]],
        "",
        f"官方 PDF：{p['pdf']}" if p["pdf"] else "官方 PDF 链接暂未找到，需在公告原文页面上获取。",
        f"公告原文：{page}",
        "",
        "导入方法：在 Claude 里说「导入 " + build.month_cn(p["month"]) + "排期」，"
        "或在本地运行",
        "",
        "```bash",
        f"python run.py --import {p['pdf'] or '<PDF 路径或网址>'} {p['month']}",
        "```",
        "",
        "导入后提交并推送，GitHub 会以机器人身份另开一条排期更新的 Issue（会发邮件）。",
    ]
    notice_path().write_text("\n".join(lines), encoding="utf-8", newline="\n")


def import_pdf(args: list[str], now: datetime) -> dict:
    """手动导入公告 PDF：--import <PDF 路径或网址> <YYYY-MM> [PDF 网址]。
    自动抓取失效时的后备（在本地电脑上运行，本地访问国务院网站不受拦截），
    导入后照常比对、生成网页、写通知。"""
    if len(args) < 2 or not re.fullmatch(r"\d{4}-\d{2}", args[1]):
        raise SystemExit("用法：python run.py [--ci] --import <PDF 路径或网址> <YYYY-MM> [PDF 网址]")
    path, ym = args[0], args[1]
    pdf_default, page = month_urls(ym)
    if path.startswith("http"):
        resp = requests.get(path, headers={"User-Agent": UA}, timeout=60)
        resp.raise_for_status()
        data, pdf_url = resp.content, path
    else:
        data = Path(path).read_bytes()
        pdf_url = args[2] if len(args) > 2 and args[2].startswith("http") else pdf_default
    if not data.startswith(b"%PDF"):
        raise SystemExit(f"{path} 不是 PDF 文件")
    b = {"month": ym, "pdf": pdf_url, "page": page, "charts": parse_pdf(data), "fetched_at": now.isoformat(timespec="seconds")}
    build.save_bulletin(b)
    print(f"已从 {path} 导入 {ym} 公告")
    return b


if __name__ == "__main__":
    raise SystemExit(main())
