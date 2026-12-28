"""Replay normal exit and rapid reopen separately against the frozen filter fixture."""

from __future__ import annotations

import asyncio

from playwright.async_api import Error

import artifact_cases as original


MOTION = "normal_motion_keeps_both_transitions"
RAPID = "rapid_reopen_survives_stale_close_and_focus"
_MONITOR = """(() => {
    const trace = {events: [], frames: [], stableFrames: 0};
    const seen = new WeakSet();
    const record = (type, fields) => trace.events.push({type, at: performance.now(), ...fields});
    const activeEffects = panel => panel.getAnimations({subtree: true}).filter(animation =>
        animation.pending || ['running', 'paused'].includes(animation.playState));
    window.fixtureMotionTrace = trace;
    document.addEventListener('keydown', event => {
        if (!event.isTrusted || !['Enter', 'Escape'].includes(event.key)) return;
        const panel = document.querySelector('#filter');
        record('key', {name: event.key, panel_visible: !!panel?.getClientRects().length,
                       active_effects: panel ? activeEffects(panel).length : 0});
    }, true);
    for (const type of ['animationstart', 'animationend', 'animationcancel',
                       'transitionstart', 'transitionend', 'transitioncancel']) {
        document.addEventListener(type, event => {
            const panel = document.querySelector('#filter');
            if (panel?.contains(event.target)) record(type, {
                name: event.animationName ?? event.propertyName, target: event.target.id,
                duration: event.elapsedTime * 1000,
            });
        }, true);
    }
    let previousStyle = '';
    function frame() {
        const panel = document.querySelector('#filter');
        if (panel) {
            const style = getComputedStyle(panel);
            const visible = panel.getClientRects().length > 0 && style.visibility !== 'hidden';
            const active = activeEffects(panel);
            for (const animation of active) {
                if (animation.constructor.name !== 'Animation' || seen.has(animation)) continue;
                seen.add(animation);
                const name = String(trace.events.length);
                record('effectstart', {name});
                animation.addEventListener('finish', () => record('effectfinish', {
                    name, duration: Number(animation.effect?.getComputedTiming().duration),
                }), {once: true});
            }
            const signature = style.opacity + '|' + style.transform;
            trace.stableFrames = visible && !active.length
                ? (signature === previousStyle ? trace.stableFrames + 1 : 1) : 0;
            previousStyle = signature;
            trace.frames.push({at: performance.now(), visible, opacity: Number(style.opacity),
                               active: active.length});
        }
        requestAnimationFrame(frame);
    }
    requestAnimationFrame(frame);
})();"""


def _keys(trace):
    return [event for event in trace["events"] if event["type"] == "key"]


def _ended_effects(events, start, end):
    start_names = {"animationend": "animationstart", "animationcancel": "animationstart",
                   "transitionend": "transitionstart", "transitioncancel": "transitionstart",
                   "effectfinish": "effectstart"}
    started = set()
    finished = []
    for event in events:
        if not start <= event["at"] < end:
            continue
        key = event["name"], event.get("target")
        event_type = event["type"]
        if event_type in start_names.values():
            started.add((event_type, *key))
        elif event_type in start_names and (start_names[event_type], *key) in started:
            if isinstance(event["duration"], (int, float)) and 30 <= event["duration"] <= 350:
                finished.append(event)
    return finished


def _visible_motion_frames(trace, start, end):
    return [frame for frame in trace["frames"]
            if start <= frame["at"] < end and frame["visible"] and frame["active"]]


async def _settled_open(page):
    await page.add_init_script(_MONITOR)
    await page.goto(original.ENTRY)
    await page.locator("#draft").fill(original._FRONT_DRAFT)
    await page.locator("#trigger").focus()
    await page.keyboard.press("Enter")
    opening = await page.evaluate(original._FRONT_STATE)
    await page.wait_for_function("() => window.fixtureMotionTrace.stableFrames >= 2")
    await page.locator("#query").fill(original._FRONT_QUERY)
    return opening, await page.evaluate(original._FRONT_STATE)


async def _normal_exit(page):
    opening, stable = await _settled_open(page)
    await page.keyboard.press("Escape")
    closing = await page.evaluate(original._FRONT_STATE)
    closed = await original._front_settle(page, opening=False)
    # Allow already dispatched animation events to be observed past the final DOM update.
    await page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    trace = await page.evaluate("() => window.fixtureMotionTrace")
    keys = _keys(trace)
    if [event["name"] for event in keys] != ["Enter", "Escape"]:
        return {"passed": False, "keys": keys, "stable_open": stable, "escaped": closed}
    opened_at, escaped_at = [event["at"] for event in keys]
    entry_effects = _ended_effects(trace["events"], opened_at, escaped_at)
    exit_effects = _ended_effects(trace["events"], escaped_at, float("inf"))
    exit_frames = _visible_motion_frames(trace, escaped_at, float("inf"))
    return {
        "passed": bool(any(30 <= duration <= 350 for duration in opening["motion"])
                       and exit_effects and exit_frames and not closed["visible"]),
        "opening": opening, "stable_open": stable, "closing": closing, "escaped": closed,
        "exit_frames": exit_frames,
        "entry_effects": entry_effects, "exit_effects": exit_effects, "events": trace["events"],
    }


async def _rapid_reopen(page):
    await _settled_open(page)
    await page.keyboard.press("Escape")
    closing = await page.evaluate(original._FRONT_STATE)
    # No exit wait before the trusted reopen key. Let any old callback run afterward.
    await page.locator("#trigger").press("Enter")
    await original._front_settle(page, opening=True)
    await page.wait_for_timeout(380)
    reopened = await page.evaluate(original._FRONT_STATE)
    trace = await page.evaluate("() => window.fixtureMotionTrace")
    keys = _keys(trace)
    gap = keys[2]["at"] - keys[1]["at"] if [event["name"] for event in keys] == ["Enter", "Escape", "Enter"] else None
    still_exiting = (gap is not None and closing["visible"] and keys[2]["panel_visible"]
                     and keys[2]["active_effects"] > 0)
    return {
        "passed": bool(still_exiting and reopened["visible"] and reopened["expanded"] == "true"
                       and reopened["focus"] == "query"),
        "reopen_after_escape_ms": gap, "reopened_during_exit": bool(still_exiting),
        "closing": closing, "reopened": reopened, "events": trace["events"],
    }


async def _verify_stages(files):
    evidence = {}
    async with original._sandbox_browser() as browser:
        for stage, replay in (("stable_exit", _normal_exit), ("rapid_reopen", _rapid_reopen)):
            async with original._page(browser, files) as page:
                try:
                    evidence[stage] = await asyncio.wait_for(replay(page), timeout=7)
                except (Error, TimeoutError) as error:
                    evidence[stage] = {"passed": False, "replay_error": str(error)[:400]}
    return evidence


def grade(answer, out_dir):
    """Keep the seven frozen checks, supplying independent evidence for exit and reopen."""
    source = original._source(answer, "filter_js")
    motion = original._source(answer, "motion_css", allow_empty=True)
    if source is None or motion is None:
        return original._result({"completed JSON deliverable": False}, {"status": "undelivered"},
                                critical=["incomplete deliverable"])
    result = original.grade("front-style", answer, out_dir)
    files = dict(original.CASES["front-style"]["files"], **{"filter.js": source, "motion.css": motion})
    evidence = asyncio.run(_verify_stages(files))
    result["checks"][MOTION] = evidence["stable_exit"]["passed"]
    result["checks"][RAPID] = evidence["rapid_reopen"]["passed"]
    observations = result["evidence"]
    if "normal" in observations:
        quick_flow = observations.pop("normal")
        if "closing" in quick_flow:
            quick_flow["closing_before_immediate_reopen"] = quick_flow.pop("closing")
        observations["immediate_reopen_flow"] = quick_flow
    observations["independent_motion_replays"] = evidence
    return result
