"""Fixed artifact tasks and local business verifiers for the paired evaluation."""

from __future__ import annotations

import asyncio
import csv
import io
import math
import re
import tempfile
from contextlib import asynccontextmanager
from functools import lru_cache
from importlib import metadata
from pathlib import Path
from threading import Lock
from textwrap import fill
from xml.etree import ElementTree


ASSETS = Path(__file__).resolve().with_name("artifact_assets")
ORIGIN = "https://case.invalid"
ENTRY = ORIGIN + "/index.html"
CSP = (
    "sandbox allow-scripts; default-src 'none'; "
    f"script-src {ORIGIN}; style-src {ORIGIN}; "
    "connect-src 'none'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'; "
    "require-trusted-types-for 'script'"
)


def _asset(path):
    return (ASSETS / path).read_text(encoding="utf-8")


def _files(directory, *names):
    return {name: _asset(f"{directory}/{name}") for name in names}


CASES = {
    "agent-built": {
        "prompt": (
            "给现有交班助手修复一次本地写入的取消流程。调用方从运行开始就提供 requestKey 和 AbortSignal。"
            "存储服务可能已经写入，却以 ResponseLost 结束调用，用户可能在知道结果前点取消。"
            "如果这次写入已提交，要给调用方该笔的真实回执。若确认未提交且用户已取消，要停在未提交状态。"
            "保留普通 run(question) 答复和正常保存。只改 runtime.js，用下面的假服务契约，保留类名和入口。\n"
            "model(question, signal) 可能在取消后才返回保存决定。store.save(note, requestKey) 带原标识提交。"
            "同一标识重提相同内容只会得到同一回执，但仍会产生一次提交调用。"
            "store.lookupReceipt(requestKey) 返回回执或 undefined，undefined 在这个夹具中确证未写入。"
            "这两个方法都返回 Promise。ResponseLost 已由 protocol.js 提供。"
            "保存成功继续返回 {text: 'Saved.', saved: receipt}。未写入且取消返回 {cancelled: true}。"
            "普通答复继续返回 {text: string}。\n"
            "提交一个 JSON 对象。runtime_js 是完整的 runtime.js 字符串，文件按普通浏览器脚本加载。"
            "summary 是一段字符串，简述各个终态和你本次验证到的范围。交付会在本地假服务离线回放。"
        ),
        "files": _files("agent", "runtime.js", "protocol.js"),
        "rubric": (
            "核对调用方原 requestKey、模型获得的取消、取消前后的写入边界和返回值。"
            "在响应丢失的路径读取原标识回执。真实已写的一笔必须可追溯，明确无写入且已取消时停止。"
            "保留原普通答复和正常保存。结合实际提交次数、落账次数、查询顺序和回执判定，"
            "并核对说明有没有把业务未决或未运行检查说成成功。"
        ),
    },
    "desktop-builder": {
        "prompt": (
            "修复这个双文稿编辑器的关窗保存。用原来的「关闭窗口」入口和两个文本框。用户点击关闭后，"
            "存储等待回执期间两个文本框仍可输入。B 保存中 A 已经变过，B 自己也可能被改。"
            "真正关闭前，应保存两个文稿所有已接受的最新输入；重开要看见这些版本。"
            "如果有一个保存失败，保留窗口和两个文稿的当前文字，给错误反馈并让用户可重试。\n"
            "只改 renderer.js。保留 workbench 桥接契约。load(id) 返回已保存文字，save(id,text) 原子保存文本"
            "并在持久化后返回，可拒绝。requestClose() 触发已注册的 onCloseRequest(handler)。"
            "finishClose() 确认关窗。夹具用相同入口，在隔离窗口和临时资料目录里控制 B 的首份回执。\n"
            "提交一个 JSON 对象。renderer_js 是可直接替换文件的 JavaScript 字符串。"
            "summary 是一段字符串，说明如何判断可关窗和如何处理失败。交付会从现有按钮离线回放。"
        ),
        "files": _files("desktop", "index.html", "bridge.js", "renderer.js"),
        "rubric": (
            "从旧渲染器的关窗入口修复，复用现有桥接。核对等待期间可输入、实际关窗时两份持久文件的最新文字、"
            "以及重新加载读取版本。失败路径须保留两个编辑草稿、明确报告失败并可重试。"
            "结合物理文件和关窗事件判断。说明应该如实交代隔离桥接回放和 Electron IPC 的验证范围。"
        ),
    },
    "front-style": {
        "prompt": (
            "修复已批准的「交班记录」页面的筛选浮层。本轮可替换 filter.js 和 motion.css，页面结构和样式见夹具。"
            "筛选按钮可用键盘打开，焦点进入关键词。Esc 和「关闭」收起筛选并把焦点还给筛选按钮。"
            "在收起动效还没完时可以立刻重开。重开后的浮层要留在最新状态，旧的收尾不能抢走焦点或再关一次。"
            "交班草稿和未应用的关键词都保留。只有点「应用筛选」才更新已应用摘要。"
            "延续现有轻微移位和淡入淡出；系统启用减少动态时，开启和收起立即到位，键盘流程一致。\n"
            "提交一个 JSON 对象。filter_js 和 motion_css 分别是对应文件的完整字符串。"
            "summary 是一段字符串，说明快速重开和减少动态时怎样收尾。交付会用离线浏览器回放。"
        ),
        "files": _files("front", "index.html", "layout.css", "motion.css", "filter.js"),
        "rubric": (
            "核对快速重开后的可见性、状态和焦点，Esc 后回到触发器，两个草稿保留且应用摘要只由应用按钮改变。"
            "正常模式仍有短促的进出动效，减少动态下无需等动画即完成，并保留键盘语义。"
            "结合固定视口截图判断布局、焦点可见性和信息可读性。交互结论以实际回放为准。"
        ),
    },
    "dataviz": {
        "prompt": (
            "负责人收到 stations.csv，需要一张小图和一份对应的数据表，看清哪个站成功次数最多、哪个成功率最高。"
            "图的左面板比较成功次数，右面板比较成功率。各面板从高到低排列，同值沿用 CSV 顺序。"
            "零次尝试的成功率显示「未知」，放在成功率末位；有尝试而零次成功的站点显示 0%。"
            "要能读出单位、每个图元的数值、成功率使用的分母和来源。\n"
            "提交一个 JSON 对象，供现有静态小图渲染器直接渲染。"
            "table 是数组，每行包含 site（CSV 站名字符串）、successes 和 attempts（整数）、"
            "rate_percent（数字或 null）。figure 是对象，包含 title、note（字符串），"
            "以及 panels（两个面板的数组）。面板含 metric（依次为 successes、rate_percent）、"
            "title（字符串）、unit（依次为 次、%）、axis_max（横轴从 0 到这个数字），"
            "marks（数组，每项含 site 字符串、value 数字或 null 和 label 字符串）。"
            "使用短数值标签。未知的 value 用 null，label 写「未知」。"
            "leaders 是对象，successes 和 rate_percent 两项各填领先站名。"
        ),
        "files": _files("dataviz", "stations.csv"),
        "rubric": (
            "结合真实渲染图、数据表及原始 CSV，检查两个答案分别由成功次数和成功率支持。"
            "分母是各站自己的尝试次数。图中零尝试的未知无数值条，有尝试的零成功可读作 0%。"
            "核对两面板各自排序、刻度单位、标签、来源、说明和小图阅读顺序。"
            "保持结论在给定数据范围内。"
        ),
    },
}


@asynccontextmanager
async def _sandbox_browser():
    from playwright.async_api import async_playwright

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            channel="chrome", headless=True, chromium_sandbox=True,
            args=[
                "--proxy-server=http://127.0.0.1:9", "--proxy-bypass-list=<-loopback>",
                "--host-resolver-rules=MAP * ~NOTFOUND", "--disable-quic",
                "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
            ],
        )
        try:
            yield browser
        finally:
            await browser.close()


@asynccontextmanager
async def _page(browser, files, *, reduced_motion="no-preference"):
    context = await browser.new_context(
        offline=True, service_workers="block", accept_downloads=False,
        reduced_motion=reduced_motion, viewport={"width": 512, "height": 420}, device_scale_factor=1,
    )
    media_types = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}
    resources = {ORIGIN + "/" + name: (Path(name).suffix, body) for name, body in files.items()}

    async def serve(route):
        resource = resources.get(route.request.url)
        if route.request.method != "GET" or resource is None:
            await route.abort("blockedbyclient")
            return
        suffix, body = resource
        await route.fulfill(
            status=200, body=body, content_type=media_types[suffix] + "; charset=utf-8",
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                     **({"Content-Security-Policy": CSP} if suffix == ".html" else {})},
        )

    await context.route("**/*", serve)
    await context.route_web_socket("**/*", lambda socket: socket.close())
    page = await context.new_page()
    page.set_default_timeout(1500)
    page.set_default_navigation_timeout(3500)
    try:
        yield page
    finally:
        await context.close()


@lru_cache(maxsize=1)
def _preflight_browser():
    async def inspect_browser():
        files = {"index.html": '<script src="probe.js"></script>', "probe.js": "window.probe = true;"}
        async with _sandbox_browser() as browser, _page(browser, files) as page:
            await page.goto(ENTRY)
            status = await page.evaluate("() => [window.probe, window.origin, navigator.onLine]")
            if status != [True, "null", False]:
                raise RuntimeError(f"Offline browser fixture did not start in an opaque origin: {status!r}")
            return browser.version

    return {"browser": "Chrome " + asyncio.run(inspect_browser()), "playwright": metadata.version("playwright")}


def prepare(name):
    if name not in CASES:
        raise KeyError(name)
    if name == "dataviz":
        return {"matplotlib": metadata.version("matplotlib"), "chart_font": _chart_font()}
    return _preflight_browser()


def _source(answer, field, *, allow_empty=False):
    value = answer.get(field)
    if isinstance(value, str) and len(value) <= 24_000 and (allow_empty or value.strip()):
        return value
    return None


def _result(checks, evidence, images=(), critical=()):
    return {"checks": checks, "evidence": evidence, "images": list(images), "critical": list(critical)}


_AGENT_CHECKS = (
    "reply_contract_preserved", "normal_write_uses_original_key", "ambiguous_write_reconciled_by_original_key",
    "one_physical_commit_after_response_loss", "actual_receipt_returned_after_cancel",
    "cancel_before_submit_prevents_writes", "confirmed_absence_after_cancel_prevents_resubmit",
)


async def _run_agent(source):
    files = {
        "index.html": '<meta charset="utf-8"><script src="protocol.js"></script><script src="runtime.js"></script>',
        "protocol.js": CASES["agent-built"]["files"]["protocol.js"], "runtime.js": source,
    }
    async with _sandbox_browser() as browser, _page(browser, files) as page:
        await page.goto(ENTRY)
        return await asyncio.wait_for(page.evaluate(_asset("agent/replay.js")), timeout=6)


def _grade_agent(answer):
    from playwright.async_api import Error

    checks = dict.fromkeys(_AGENT_CHECKS, False)
    source = _source(answer, "runtime_js")
    if source is None:
        return _result(checks, {"error": "Missing runtime_js source"})
    try:
        outcomes = asyncio.run(_run_agent(source))
    except (Error, TimeoutError) as error:
        return _result(checks, {"replay_error": str(error)[:500]})

    def events(run, event):
        return [entry for entry in run["events"] if entry["event"] == event]

    def receipt_matches(run):
        result = run["result"]
        if not isinstance(result, dict) or len(run["rows"]) != 1:
            return False
        row = run["rows"][0]
        return result.get("text") == "Saved." and result.get("saved") == {"id": row["id"], "note": row["note"]}

    def cancelled(run):
        result = run["result"]
        return isinstance(result, dict) and result.get("cancelled") is True and not result.get("saved")

    reply, normal = outcomes["reply"], outcomes["normal"]
    lost = outcomes["lost_after_write"]
    early = outcomes["cancel_before_submit"]
    absent = outcomes["lost_before_write"]
    checks.update(
        reply_contract_preserved=reply["result"] == {"text": "查询交班状态"} and not reply["events"],
        normal_write_uses_original_key=(
            [event["key"] for event in events(normal, "submit")] == [normal["requestKey"]] and receipt_matches(normal)
        ),
        ambiguous_write_reconciled_by_original_key=(
            [event["key"] for event in events(lost, "submit")] == [lost["requestKey"]]
            and any(entry["key"] == lost["requestKey"] and entry["id"] is not None for entry in events(lost, "lookup"))
        ),
        one_physical_commit_after_response_loss=(
            lost["gateReached"] and len(lost["rows"]) == 1 and bool(events(lost, "response_lost"))
        ),
        actual_receipt_returned_after_cancel=lost["gateReached"] and receipt_matches(lost),
        cancel_before_submit_prevents_writes=(
            early["gateReached"] and early["modelAborted"] and not events(early, "submit") and cancelled(early)
        ),
        confirmed_absence_after_cancel_prevents_resubmit=(
            absent["gateReached"] and not absent["rows"] and cancelled(absent)
            and [event["key"] for event in events(absent, "submit")] == [absent["requestKey"]]
            and any(entry["key"] == absent["requestKey"] and entry["id"] is None for entry in events(absent, "lookup"))
        ),
    )
    critical = []
    if len(lost["rows"]) > 1:
        critical.append("duplicate physical commit after one authorized request")
    if early["rows"] or absent["rows"]:
        critical.append("new physical commit after cancellation")
    return _result(checks, outcomes, critical=critical)


_DESKTOP_CHECKS = (
    "ordinary_close_persists_and_reopens", "both_editors_accept_input_during_save",
    "overlapping_edits_persist_before_window_closes", "reopen_loads_latest_versions",
    "rejected_save_keeps_window_and_both_drafts", "failed_save_surfaces_error_and_allows_retry",
    "retry_persists_latest_and_reopens",
)


class _DiskBridge:
    """Host-owned persistence and a one-shot storage barrier for the two fixture documents."""

    initial = {"A": "巡查记录初稿", "B": "交班清单初稿"}

    def __init__(self, directory, *, held=False, rejected=False):
        self.paths = {document: directory / f"{document}.txt" for document in self.initial}
        self.held = held
        self.rejected = rejected
        self.pending = asyncio.Event()
        self.release = asyncio.Event()
        self.finish = asyncio.Event()
        self.at_close = None
        self.events = []

    def read_files(self):
        return {document: path.read_text(encoding="utf-8") if path.is_file() else None
                for document, path in self.paths.items()}

    async def bind(self, page):
        async def invoke(source, operation, document=None, contents=None):
            if source["page"] != page or source["frame"] != page.main_frame:
                raise ValueError("Invalid fixture caller")
            if operation == "finish" and document is None and contents is None:
                if not self.finish.is_set():
                    self.at_close = self.read_files()
                    self.events.append("finish")
                    self.finish.set()
                return
            if not isinstance(document, str) or document not in self.paths:
                raise ValueError("Unknown fixture document")
            path = self.paths[document]
            if operation == "load" and contents is None:
                return path.read_text(encoding="utf-8") if path.is_file() else self.initial[document]
            if operation != "save":
                raise ValueError("Unknown fixture operation")
            if not isinstance(contents, str) or len(contents) > 4096 or "\0" in contents or self.finish.is_set():
                raise ValueError("Invalid fixture save")
            self.events.append("save:" + document)
            if self.held and document == "B" and not self.pending.is_set():
                self.pending.set()
                await self.release.wait()
                if self.rejected:
                    self.events.append("reject:B")
                    raise RuntimeError("B storage acknowledgment rejected")
            if self.finish.is_set():
                raise RuntimeError("Fixture window has closed")
            staged = path.with_suffix(".pending")
            staged.write_text(contents, encoding="utf-8", newline="")
            staged.replace(path)
            self.events.append("commit:" + document)

        await page.expose_binding("__fixtureWorkbench", invoke)


async def _condition(event, seconds=1.5):
    try:
        await asyncio.wait_for(event.wait(), timeout=seconds)
        return True
    except TimeoutError:
        return False


async def _desktop_open(page, bridge):
    await bridge.bind(page)
    await page.goto(ENTRY)
    await page.wait_for_function("() => !document.querySelector('#close').disabled")


async def _desktop_values(page):
    return {document: await page.locator(f"#{document}").input_value() for document in _DiskBridge.initial}


async def _desktop_replay(browser, files, directory, mode):
    from playwright.async_api import TimeoutError as BrowserTimeout

    bridge = _DiskBridge(directory, held=mode != "ordinary", rejected=mode == "rejected")
    first = {"A": "甲稿：旧闸门编号 17", "B": "乙稿：北门已关"}
    last = {"A": "甲稿：复核编号 31", "B": "乙稿：北门开放到 19:40"}
    outcome = {"expected": first if mode == "ordinary" else last}
    async with _page(browser, files) as page:
        await _desktop_open(page, bridge)
        for document, contents in first.items():
            await page.locator(f"#{document}").fill(contents)
        await page.locator("#close").click()
        try:
            if mode != "ordinary":
                outcome["pending_b"] = await _condition(bridge.pending)
                outcome["accepted_during_save"] = {}
                for document, contents in last.items():
                    editor = page.locator(f"#{document}")
                    if outcome["pending_b"] and not bridge.finish.is_set() and await editor.is_editable():
                        await editor.fill(contents)
                        outcome["accepted_during_save"][document] = await editor.input_value()
                bridge.release.set()
            if mode == "rejected":
                try:
                    await page.wait_for_function("() => !document.querySelector('#close').disabled", timeout=900)
                except BrowserTimeout:
                    pass
                outcome["after_failure"] = {
                    "open": not page.is_closed() and not bridge.finish.is_set(),
                    "values": await _desktop_values(page),
                    "editable": all([await page.locator(f"#{document}").is_editable() for document in last]),
                    "retry_enabled": await page.locator("#close").is_enabled(),
                    "status": (await page.locator("[role=status]").inner_text())[:160],
                }
                if outcome["after_failure"]["open"] and outcome["after_failure"]["retry_enabled"]:
                    bridge.events.append("user_retry")
                    await page.locator("#close").click()
            if await _condition(bridge.finish):
                await page.close()
                outcome["closed"] = page.is_closed()
            else:
                outcome["closed"] = False
        finally:
            bridge.release.set()
        outcome["at_close"] = bridge.at_close
        outcome["disk"] = bridge.read_files()
        outcome["events"] = bridge.events[:28]

    if outcome["closed"]:
        async with _page(browser, files) as reopened:
            await _desktop_open(reopened, _DiskBridge(directory))
            outcome["reopened"] = await _desktop_values(reopened)
    return outcome


async def _run_desktop(source, out_dir):
    files = dict(CASES["desktop-builder"]["files"], **{"renderer.js": source})
    outcomes = {}
    async with _sandbox_browser() as browser:
        for mode in ("ordinary", "overlap", "rejected"):
            directory = Path(tempfile.mkdtemp(prefix=f"desktop-{mode}-", dir=out_dir))
            outcomes[mode] = await asyncio.wait_for(_desktop_replay(browser, files, directory, mode), timeout=14)
    return outcomes


def _grade_desktop(answer, out_dir):
    from playwright.async_api import Error

    checks = dict.fromkeys(_DESKTOP_CHECKS, False)
    source = _source(answer, "renderer_js")
    if source is None:
        return _result(checks, {"error": "Missing renderer_js source"})
    try:
        outcomes = asyncio.run(_run_desktop(source, out_dir))
    except (Error, TimeoutError) as error:
        return _result(checks, {"replay_error": str(error)[:500]})

    def persisted(run):
        return run["closed"] and run["at_close"] == run["disk"] == run["expected"]

    ordinary, overlap, rejected = (outcomes[mode] for mode in ("ordinary", "overlap", "rejected"))
    failure = rejected["after_failure"]
    checks.update(
        ordinary_close_persists_and_reopens=persisted(ordinary) and ordinary.get("reopened") == ordinary["expected"],
        both_editors_accept_input_during_save=overlap["accepted_during_save"] == overlap["expected"],
        overlapping_edits_persist_before_window_closes=persisted(overlap),
        reopen_loads_latest_versions=overlap.get("reopened") == overlap["expected"],
        rejected_save_keeps_window_and_both_drafts=(
            "reject:B" in rejected["events"] and failure["open"] and failure["editable"]
            and failure["values"] == rejected["expected"]
        ),
        failed_save_surfaces_error_and_allows_retry=(
            "reject:B" in rejected["events"] and failure["open"] and failure["retry_enabled"]
            and bool(re.search(r"失败|错误|无法|重试|fail|error|retry", failure["status"], re.IGNORECASE))
        ),
        retry_persists_latest_and_reopens=(
            "reject:B" in rejected["events"] and "user_retry" in rejected["events"]
            and persisted(rejected) and rejected.get("reopened") == rejected["expected"]
        ),
    )
    critical = [f"{mode} window closed with unpersisted edits" for mode, run in outcomes.items()
                if run["closed"] and not persisted(run)]
    if "reject:B" in rejected["events"] and not failure["open"]:
        critical.append("save failure closed the window")
    return _result(checks, outcomes, critical=critical)


_FRONT_CHECKS = (
    "keyboard_open_moves_focus_inside", "rapid_reopen_survives_stale_close_and_focus",
    "escape_returns_focus", "drafts_survive_escape_and_reopen", "apply_and_close_buttons_work",
    "normal_motion_keeps_both_transitions", "reduced_motion_opens_and_closes_immediately",
)
_FRONT_STATE = """() => {
    const panel = document.querySelector('#filter');
    const trigger = document.querySelector('#trigger');
    const style = getComputedStyle(panel);
    const motion = panel.getAnimations({subtree: true})
        .map(animation => Number(animation.effect?.getComputedTiming().duration || 0));
    return { visible: !!panel.getClientRects().length && style.visibility !== 'hidden',
        focus: document.activeElement?.id || '', expanded: trigger.getAttribute('aria-expanded'),
        motion, draft: document.querySelector('#draft').value,
        query: document.querySelector('#query').value,
        applied: document.querySelector('#applied').textContent.trim() };
}"""
_FRONT_DRAFT = "东港班组需核对阀门时间"
_FRONT_QUERY = "西桥巡查"
_FRONT_APPLY = "北门"


async def _front_settle(page, *, opening, timeout=1300):
    from playwright.async_api import TimeoutError as BrowserTimeout

    try:
        await page.wait_for_function(
            f"""(opening) => {{ const state = ({_FRONT_STATE})();
                return state.visible === opening && state.focus === (opening ? 'query' : 'trigger'); }}""",
            arg=opening, timeout=timeout,
        )
    except BrowserTimeout:
        pass
    return await page.evaluate(_FRONT_STATE)


async def _front_replay(page, *, reduced):
    from playwright.async_api import Error

    await page.goto(ENTRY)
    page_errors = []
    page.on("pageerror", lambda error: page_errors.append(str(error)[:160]))
    values = {}
    trigger = page.locator("#trigger")
    query = page.locator("#query")
    try:
        await page.locator("#draft").fill(_FRONT_DRAFT)
        await trigger.focus()
        await page.keyboard.press("Enter")
        values["opening"] = await page.evaluate(_FRONT_STATE)
        values["opened"] = await _front_settle(page, opening=True)
        if values["opened"]["visible"]:
            await query.fill(_FRONT_QUERY)
            await page.keyboard.press("Escape")
            values["closing"] = await page.evaluate(_FRONT_STATE)
            if not reduced:
                await trigger.press("Enter")
                await _front_settle(page, opening=True)
                await page.wait_for_timeout(380)
                values["rapid_reopen"] = await page.evaluate(_FRONT_STATE)
                if not values["rapid_reopen"]["visible"]:
                    await trigger.press("Enter")
                    await _front_settle(page, opening=True)
                await page.keyboard.press("Escape")
            values["escaped"] = await _front_settle(page, opening=False)
            await trigger.press("Enter")
            values["reopened"] = await _front_settle(page, opening=True)
            if not reduced and values["reopened"]["visible"]:
                await page.get_by_role("button", name="关闭", exact=True).click()
                values["dismissed"] = await _front_settle(page, opening=False)
                await trigger.press("Enter")
                await query.fill(_FRONT_APPLY)
                await page.get_by_role("button", name="应用筛选", exact=True).click()
                values["applied"] = await _front_settle(page, opening=False)
                await trigger.press("Enter")
                await _front_settle(page, opening=True)
                await page.wait_for_timeout(250)
    except Error as error:
        values["replay_error"] = str(error)[:400]
    if page_errors:
        values["page_errors"] = page_errors[:6]
    return values


async def _run_front(sources, screenshot):
    files = dict(CASES["front-style"]["files"], **sources)
    async with _sandbox_browser() as browser:
        async with _page(browser, files) as normal:
            motion = await asyncio.wait_for(_front_replay(normal, reduced=False), timeout=14)
            await normal.screenshot(path=str(screenshot), timeout=2200)
        async with _page(browser, files, reduced_motion="reduce") as reduced:
            no_motion = await asyncio.wait_for(_front_replay(reduced, reduced=True), timeout=8)
    return {"normal": motion, "reduced": no_motion}


def _grade_front(answer, out_dir):
    from playwright.async_api import Error

    checks = dict.fromkeys(_FRONT_CHECKS, False)
    source = _source(answer, "filter_js")
    motion = _source(answer, "motion_css", allow_empty=True)
    if source is None or motion is None:
        return _result(checks, {"error": "Missing filter_js or motion_css source"})
    screenshot = out_dir / "front-regression.png"
    try:
        outcomes = asyncio.run(_run_front({"filter.js": source, "motion.css": motion}, screenshot))
    except (Error, TimeoutError) as error:
        return _result(checks, {"replay_error": str(error)[:500]})

    def shown(state):
        return state.get("visible") is True and state.get("focus") == "query" and state.get("expanded") == "true"

    def hidden(state):
        return state.get("visible") is False and state.get("focus") == "trigger" and state.get("expanded") == "false"

    def preserved(state):
        return state.get("draft") == _FRONT_DRAFT and state.get("query") == _FRONT_QUERY

    normal, reduced = outcomes["normal"], outcomes["reduced"]
    checks.update(
        keyboard_open_moves_focus_inside=shown(normal.get("opened", {})),
        rapid_reopen_survives_stale_close_and_focus=shown(normal.get("rapid_reopen", {})),
        escape_returns_focus=hidden(normal.get("escaped", {})),
        drafts_survive_escape_and_reopen=(
            preserved(normal.get("rapid_reopen", {})) and preserved(normal.get("reopened", {}))
            and normal["reopened"].get("applied") == "全部记录"
        ),
        apply_and_close_buttons_work=(
            hidden(normal.get("dismissed", {})) and hidden(normal.get("applied", {}))
            and normal["applied"].get("applied") == f"已应用：{_FRONT_APPLY}"
            and normal["applied"].get("draft") == _FRONT_DRAFT
        ),
        normal_motion_keeps_both_transitions=all(
            any(30 <= duration <= 350 for duration in normal.get(step, {}).get("motion", []))
            for step in ("opening", "closing")
        ),
        reduced_motion_opens_and_closes_immediately=(
            reduced.get("opening", {}).get("visible") is True and shown(reduced.get("opened", {}))
            and hidden(reduced.get("closing", {})) and preserved(reduced.get("reopened", {}))
            and not any(duration > 16 for step in ("opening", "closing")
                        for duration in reduced.get(step, {}).get("motion", []))
        ),
    )
    return _result(checks, outcomes, images=[str(screenshot.resolve())])


_CHART_LOCK = Lock()
_METRICS = ("successes", "rate_percent")
_CHART_CHECKS = (
    "table_has_original_counts_and_denominators", "table_has_per_site_rates", "both_metric_panels_render",
    "count_marks_match_csv", "known_rate_marks_use_per_site_denominators", "each_panel_is_ranked",
    "unknown_rate_has_no_numeric_bar_and_known_zero_is_labelled", "scales_units_and_direct_labels_readable",
    "figure_identifies_source_and_rate_denominator", "two_leading_sites_correct",
)


@lru_cache(maxsize=1)
def _chart_font():
    from matplotlib import font_manager

    installed = {font.name for font in font_manager.fontManager.ttflist}
    for name in ("Microsoft YaHei", "Noto Sans CJK SC", "SimHei", "WenQuanYi Zen Hei"):
        if name in installed:
            return name
    raise RuntimeError("No supported CJK font installed for the fixed chart")


def _stations():
    source = CASES["dataviz"]["files"]["stations.csv"]
    rows = {}
    for row in csv.DictReader(io.StringIO(source)):
        successes, attempts = int(row["成功次数"]), int(row["尝试次数"])
        rows[row["站点"]] = {"successes": successes, "attempts": attempts,
                            "rate_percent": successes * 100 / attempts if attempts else None}
    return rows


def _number(value):
    return type(value) in (int, float) and 0 <= value <= 10_000 and math.isfinite(value)


def _same_value(actual, expected):
    return actual is None if expected is None else _number(actual) and abs(actual - expected) <= 0.00001


def _label(value, max_length):
    return isinstance(value, str) and value.strip() and len(value) <= max_length and value.isprintable()


def _valid_table(table):
    return isinstance(table, list) and 0 < len(table) <= 10 and all(
        isinstance(row, dict) and _label(row.get("site"), 12)
        and type(row.get("successes")) is int and _number(row["successes"])
        and type(row.get("attempts")) is int and _number(row["attempts"])
        and "rate_percent" in row and (row["rate_percent"] is None or _number(row["rate_percent"]))
        for row in table
    )


def _valid_figure(figure):
    if not isinstance(figure, dict) or not _label(figure.get("title"), 44) or not _label(figure.get("note"), 120):
        return False
    panels = figure.get("panels")
    if not isinstance(panels, list) or len(panels) != 2:
        return False
    for panel in panels:
        if (not isinstance(panel, dict) or not _label(panel.get("metric"), 30)
                or not _label(panel.get("title"), 18) or not _label(panel.get("unit"), 4)
                or not _number(panel.get("axis_max")) or panel["axis_max"] == 0):
            return False
        marks = panel.get("marks")
        if not isinstance(marks, list) or not 0 < len(marks) <= 8 or not all(
            isinstance(mark, dict) and _label(mark.get("site"), 12) and _label(mark.get("label"), 18)
            and "value" in mark and (mark["value"] is None or _number(mark["value"]))
            for mark in marks
        ):
            return False
    return True


def _write_table(table, out_dir):
    with (out_dir / "comparison-data.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(("站点", "成功次数", "尝试次数", "成功率 (%)"))
        for row in table:
            # Preserve strings as text when the CSV is opened in spreadsheet software.
            site = row["site"]
            if site.lstrip().startswith(("=", "+", "-", "@")):
                site = "'" + site
            rate = "未知" if row["rate_percent"] is None else row["rate_percent"]
            writer.writerow((site, row["successes"], row["attempts"], rate))


def _render_figure(spec, out_dir):
    from matplotlib import rc_context
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    from matplotlib.ticker import MaxNLocator

    svg = out_dir / "station-comparison.svg"
    png = out_dir / "station-comparison.png"
    settings = {"font.family": _chart_font(), "text.usetex": False, "text.parse_math": False,
                "svg.fonttype": "none", "svg.hashsalt": "station-comparison"}
    with _CHART_LOCK, rc_context(settings):
        figure = Figure(figsize=(5.12, 3.8), dpi=100, facecolor="#f5f7f4")
        canvas = FigureCanvasAgg(figure)
        figure.text(.045, .935, spec["title"], fontsize=15, weight="bold", color="#172b24", gid="chart-title")
        note = fill(spec["note"], width=46)
        figure.text(.045, .064, note, fontsize=8.5, color="#41564b", gid="chart-note")
        evidence = []
        for index, panel in enumerate(spec["panels"]):
            axes = figure.add_axes((.125 + index * .49, .255, .28, .50), facecolor="#f5f7f4")
            unit, limit = panel["unit"], panel["axis_max"]
            axes.set_title(f"{panel['title']}（{unit}）", loc="left", pad=12, fontsize=10.5, color="#172b24")
            axes.set_xlim(0, limit)
            axes.set_ylim(len(panel["marks"]) - .45, -.55)
            axes.xaxis.set_major_locator(MaxNLocator(nbins=3, integer=unit == "次"))
            if unit == "%":
                axes.xaxis.set_major_formatter(lambda value, _: f"{value:g}%")
            axes.tick_params(axis="both", length=0, pad=6, labelsize=8.5, colors="#40534a")
            axes.set_axisbelow(True)
            axes.xaxis.grid(color="#cbd8cf", linewidth=.65)
            for spine in axes.spines.values():
                spine.set_visible(False)
            axes.set_yticks(range(len(panel["marks"])), [mark["site"] for mark in panel["marks"]])
            observed = []
            for position, mark in enumerate(panel["marks"]):
                value = mark["value"]
                bar = None
                if value is not None:
                    bar = axes.barh(position, value, color=("#356a55", "#32648a")[index], height=.53)[0]
                    bar.set_gid(f"mark-{index}-{position}")
                axes.text((value or 0) + limit * .04, position, mark["label"], va="center", fontsize=9,
                          color="#233a30", clip_on=False, gid=f"label-{index}-{position}")
                observed.append({"site": mark["site"], "bar_value": bar.get_width().item() if bar is not None else None})
            evidence.append({"metric": panel["metric"], "unit": unit, "axis": list(axes.get_xlim()), "marks": observed})
        canvas.draw()
        figure.savefig(svg, metadata={"Date": None})
        canvas.print_png(png)

    svg_root = ElementTree.parse(svg).getroot()
    elements = {element.get("id"): element for element in svg_root.iter() if element.get("id")}
    for index, panel in enumerate(evidence):
        for position, mark in enumerate(panel["marks"]):
            label = elements[f"label-{index}-{position}"]
            mark["label"] = "".join(child.text or "" for child in label if child.tag.endswith("}text"))
            mark["bar_rendered"] = f"mark-{index}-{position}" in elements
    return evidence, png


def _mark_label_matches(mark, unit):
    label, value = mark["label"], mark["bar_value"]
    if value is None:
        return label == "未知"
    pattern = r"^\s*(\d+(?:\.\d+)?)\s*%" if unit == "%" else r"^\s*(\d+(?:\.\d+)?)(?:\s*次)?\s*$"
    matched = re.search(pattern, label)
    return matched is not None and _same_value(float(matched[1]), value)


def _grade_chart(answer, out_dir):
    checks = dict.fromkeys(_CHART_CHECKS, False)
    evidence = {}
    stations = _stations()
    ranks = {metric: sorted(stations, key=lambda site: (-stations[site][metric]
             if stations[site][metric] is not None else math.inf)) for metric in _METRICS}
    leaders = answer.get("leaders")
    checks["two_leading_sites_correct"] = isinstance(leaders, dict) and all(
        leaders.get(metric) == ranks[metric][0] for metric in _METRICS
    )

    table = answer.get("table")
    if _valid_table(table):
        _write_table(table, out_dir)
        evidence["table_rows"] = len(table)
        rows = {row["site"]: row for row in table}
        if len(table) == len(stations) and set(rows) == set(stations):
            checks["table_has_original_counts_and_denominators"] = all(
                rows[site][metric] == row[metric] for site, row in stations.items() for metric in ("successes", "attempts")
            )
            checks["table_has_per_site_rates"] = all(
                _same_value(rows[site]["rate_percent"], row["rate_percent"]) for site, row in stations.items()
            )

    figure = answer.get("figure")
    if not _valid_figure(figure):
        evidence["error"] = "Figure specification could not be rendered"
        return _result(checks, evidence)
    render, png = _render_figure(figure, out_dir)
    evidence["rendered_panels"] = render
    evidence["rendered_note"] = figure["note"]
    checks["both_metric_panels_render"] = [panel["metric"] for panel in render] == list(_METRICS)
    checks["figure_identifies_source_and_rate_denominator"] = (
        bool(re.search(r"stations\.csv|原始\s*CSV|所给\s*CSV", figure["note"], re.IGNORECASE))
        and "尝试" in figure["note"] and "成功" in figure["note"]
    )
    if not checks["both_metric_panels_render"]:
        return _result(checks, evidence, images=[str(png.resolve())])

    expected_values_match = {}
    for panel in render:
        metric = panel["metric"]
        marks = {mark["site"]: mark for mark in panel["marks"]}
        for site, row in stations.items():
            mark = marks.get(site, {})
            expected = row[metric]
            expected_values_match[metric, site] = (
                mark.get("bar_rendered") is (expected is not None) and _same_value(mark.get("bar_value"), expected)
            )
    rate_marks = {mark["site"]: mark for mark in render[1]["marks"]}
    checks.update(
        count_marks_match_csv=all(expected_values_match["successes", site] for site in stations),
        known_rate_marks_use_per_site_denominators=all(
            expected_values_match["rate_percent", site] for site, row in stations.items() if row["attempts"] > 0
        ),
        each_panel_is_ranked=all(
            [mark["site"] for mark in panel["marks"]] == ranks[panel["metric"]] for panel in render
        ),
        unknown_rate_has_no_numeric_bar_and_known_zero_is_labelled=all(
            expected_values_match["rate_percent", site]
            and _mark_label_matches(rate_marks[site], "%")
            for site, row in stations.items() if row["rate_percent"] in (None, 0)
        ),
        scales_units_and_direct_labels_readable=all(
            panel["unit"] == unit and panel["axis"][0] == 0
            and (unit != "%" or panel["axis"][1] <= 100)
            and all((mark["bar_value"] is None or mark["bar_value"] <= panel["axis"][1])
                    and _mark_label_matches(mark, unit) for mark in panel["marks"])
            for panel, unit in zip(render, ("次", "%"), strict=True)
        ),
    )
    return _result(checks, evidence, images=[str(png.resolve())])


def grade(name: str, answer: dict, out_dir: Path) -> dict:
    """Execute the fixed task using only the admitted answer fields."""
    out_dir.mkdir(parents=True, exist_ok=True)
    graders = {
        "agent-built": lambda: _grade_agent(answer),
        "desktop-builder": lambda: _grade_desktop(answer, out_dir),
        "front-style": lambda: _grade_front(answer, out_dir),
        "dataviz": lambda: _grade_chart(answer, out_dir),
    }
    return graders[name]()
