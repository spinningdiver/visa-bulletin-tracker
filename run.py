"""一次完整的检查：查新公告 → 查 USCIS 用表 → 生成网页 → 存档。

本地运行：   python run.py
CI 运行：     python run.py --ci        （有新公告或用表变化时写出 data/changes.md 供开 Issue 用）
仅重建网页：  python run.py --rebuild   （不联网，改了 labels.yaml 或模板之后用）
手动导入：    python run.py --ci --import <PDF 路径> <YYYY-MM> [PDF 网址]
              （自动抓取失效时，把手动下载的公告 PDF 导入，照常比对并写通知）
"""

import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

import requests

import build
from scraper import TemporarilyUnavailable, fetch_bulletin, fetch_uscis_charts, month_urls, parse_pdf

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

    (build.DATA / "changes.md").write_text("\n".join(lines), encoding="utf-8", newline="\n")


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
    unreachable_since = last.get("unreachable_since")
    ym = add_month(bulletins[-1]["month"], 1) if bulletins else add_month(this_month, -1)
    if ym > add_month(this_month, 1):
        unreachable_since = None  # 下一期还不到该出的时候，这一轮无需访问，旧记录作废
    while ym <= add_month(this_month, 1):
        print(f"查询 {ym} 公告 … ", end="", flush=True)
        try:
            b = fetch_bulletin(ym, session)  # 解析失败直接抛异常，让 CI 亮红，不发布错数据
        except TemporarilyUnavailable as exc:
            # 偶发的 403／超时下一轮自然重试；持续访问不到由第 5 步告警
            print(f"暂时访问不到（{exc}），下一轮再试")
            unreachable_since = unreachable_since or now.isoformat(timespec="seconds")
            break
        unreachable_since = None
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
            "unreachable_since": unreachable_since,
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
        if ci:
            write_changes_md(notify_new, prev, uscis, [] if notify_new else uscis_changed)
        print(f"\n>> 有更新：{'新公告 ' + notify_new['month'] if notify_new else ''} {'USCIS 用表 ' + ','.join(uscis_changed) if uscis_changed else ''}")
    else:
        print("\n无更新。")

    # 5. 告警：退出码非零让 CI 亮红、GitHub 发失败邮件。
    #    2026-11 的教训：12 月 PDF 换了地址（旧地址 404），而 GitHub 服务器又一直 403，
    #    系统把两者都当成「还没发布／暂时访问不到」，悄无声息地错过了一整期。
    alarms = []
    latest = bulletins[-1]["month"] if bulletins else ""
    # USCIS 只会给已发布的公告指定用表，它都公布了而我们还没有，说明公告确实出了却没取到
    announced = [m for m, d in uscis.items() if m > latest and "family" in d and "employment" in d]
    if announced:
        alarms.append(
            f"USCIS 已公布 {'、'.join(sorted(announced))} 的 I-485 用表，说明该期公告已发布，但没有取到。"
            "多半是 PDF 地址规律变了，或 GitHub 服务器被国务院网站拦截。"
            "可下载 PDF 后用 python run.py --import <PDF 路径> <YYYY-MM> 手动导入。"
        )
    if unreachable_since and now - datetime.fromisoformat(unreachable_since) > timedelta(days=2):
        alarms.append(f"自 {unreachable_since} 起持续访问不到国务院公告 PDF（403／超时），已超过两天。")
    if not bulletins or latest < this_month:
        alarms.append(f"已到 {this_month}，仍未取到本月公告。请检查 PDF 地址规律是否变化。")
    for a in alarms:
        print(f"\n!! {a}")
    return 1 if alarms else 0


def import_pdf(args: list[str], now: datetime) -> dict:
    """手动导入一份下载好的公告 PDF：--import <PDF 路径> <YYYY-MM> [PDF 网址]。
    自动抓取失效时的后备，导入后照常比对、生成网页、写通知。"""
    if len(args) < 2 or not re.fullmatch(r"\d{4}-\d{2}", args[1]):
        raise SystemExit("用法：python run.py [--ci] --import <PDF 路径> <YYYY-MM> [PDF 网址]")
    path, ym = args[0], args[1]
    pdf_default, page = month_urls(ym)
    pdf_url = args[2] if len(args) > 2 and args[2].startswith("http") else pdf_default
    data = Path(path).read_bytes()
    if not data.startswith(b"%PDF"):
        raise SystemExit(f"{path} 不是 PDF 文件")
    b = {"month": ym, "pdf": pdf_url, "page": page, "charts": parse_pdf(data), "fetched_at": now.isoformat(timespec="seconds")}
    build.save_bulletin(b)
    print(f"已从 {path} 导入 {ym} 公告")
    return b


if __name__ == "__main__":
    raise SystemExit(main())
