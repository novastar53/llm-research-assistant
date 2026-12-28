"""Run the production Explorer in a fresh Chromium profile against disposable Git data."""

from __future__ import annotations

import argparse
import json
import platform
import shutil
import socket
import statistics
import subprocess
import tempfile
import threading
import time
import webbrowser
from collections import Counter
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn

from benchmarks.git_reads.benchmark import Fixture
from scientist.api import create_app

HERE = Path(__file__).resolve().parent
FRONTEND = HERE.parents[1] / "frontend"
MIB = 1024**2


def fixture(path: Path, size: int) -> tuple[str, str]:
    """Give two sibling leaves a common search phrase and distinct journals."""
    path.mkdir()
    repo = Fixture(path, size, 1)
    first = (size - 1) // 2 * 2 - 1
    pair = (f"exp-{first}", f"exp-{first + 1}")
    for name in pair:
        manifest = json.loads(repo.git("show", f"{repo.tips[name]}:experiment.json"))
        manifest["description"] = "Paired trial"
        files = {
            "experiment.json": json.dumps(manifest),
            "experiment.md": f"# Journal for {name}\n\n" + "Observed return improved.\n\n" * 128,
        }
        entries = ""
        for filename, body in files.items():
            oid = repo.git("hash-object", "-w", "--stdin", data=body)
            entries += f"100644 blob {oid}\t{filename}\n"
        repo.trees[name] = repo.git("mktree", data=entries)
        repo.advance(name)
    return pair


@contextmanager
def serve(path: Path | dict[str, Path], dist: Path):
    app = create_app(path, static_dir=dist)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", ws="none"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started:
                if not thread.is_alive() or time.monotonic() >= deadline:
                    raise RuntimeError("Explorer failed to start")
                time.sleep(0.01)
            yield f"http://127.0.0.1:{sock.getsockname()[1]}/"
        finally:
            server.should_exit = True
            thread.join(5)


def wait_for_focused_box(page, alias: str, overview_width: float) -> None:
    """Wait for the animated fit, checking actual screen coordinates in Chrome."""
    from playwright.sync_api import TimeoutError as PlaywrightTimeout

    try:
        page.wait_for_function(
            """([alias, overviewWidth]) => {
                const active = document.querySelector('button.canvas-region')
                if (active?.querySelector('strong')?.textContent !== alias) return false
                const viewport = active.closest('.react-flow').getBoundingClientRect()
                const box = active.getBoundingClientRect()
                return box.width > overviewWidth + 10 &&
                    box.width <= viewport.width && box.height <= viewport.height &&
                    Math.abs(box.left + box.right - viewport.left - viewport.right) < 4 &&
                    Math.abs(box.top + box.bottom - viewport.top - viewport.bottom) < 4
            }""",
            arg=[alias, overview_width],
            timeout=8000,
        )
    except PlaywrightTimeout as exc:
        geometry = page.evaluate("""() => ['.react-flow', 'button.canvas-region'].map(
            selector => document.querySelector(selector)?.getBoundingClientRect().toJSON()
        )""")
        raise RuntimeError(
            f"Off-center {alias}. Overview width {overview_width}, viewport and box {geometry}"
        ) from exc


def check_canvas(browser, folder: Path, dist: Path) -> None:
    """Check real edge geometry and revision navigation outside the timed benchmark."""
    paths = {name: folder / name for name in ("study", "methods")}
    for path in paths.values():
        path.mkdir()
    source = Fixture(paths["study"], 2, 1)
    target = Fixture(paths["methods"], 2, 1)
    pin = target.tips["exp-1"]
    target.advance("exp-1")
    manifest = json.loads(source.git("show", f"{source.tips['exp-1']}:experiment.json"))
    manifest["external_references"] = [
        {
            "repository": "@methods",
            "experiment": "exp-1",
            "commit": pin,
            "relationship": "uses_data",
        }
    ]
    oid = source.git("hash-object", "-w", "--stdin", data=json.dumps(manifest))
    source.trees["exp-1"] = source.git("mktree", data=f"100644 blob {oid}\texperiment.json\n")
    source.advance("exp-1")
    with serve(paths, dist) as url:
        page = browser.new_page()
        page.goto(url + "repos/study")
        page.locator(".exp-node").nth(1).wait_for()
        picker = page.get_by_role("button", name="Repositories · study active")
        picker.click()
        methods = page.get_by_role("checkbox", name="methods")
        if methods.is_checked() or page.locator(".canvas-card").count():
            raise RuntimeError("A new tab should start with the active repository only")
        methods.check()
        page.locator(".canvas-card").nth(1).wait_for()
        methods.press("Escape")
        if page.locator(".react-flow").count() != 1:
            raise RuntimeError("Expected a single inline canvas")
        # A perfectly vertical SVG path has a zero-width bounding box, even
        # when painted. Check the path length and stroke in Chrome instead.
        connector = page.locator(".react-flow__edge-default .react-flow__edge-path")
        connector.wait_for(state="attached")
        if not connector.evaluate("""path => {
            const style = getComputedStyle(path)
            return path.getTotalLength() > 0 && style.visibility === 'visible' &&
                style.stroke !== 'none' && style.strokeDasharray !== 'none'
        }"""):
            raise RuntimeError("Missing dashed reference connector")
        if page.locator(".react-flow__edge-smoothstep .react-flow__edge-path").count() != 2:
            raise RuntimeError("Missing local parent connectors")
        page.locator(".canvas-refs summary").click()
        page.get_by_text("Verified · historical revision").wait_for()
        page.get_by_role("button", name="Fit pair").click()
        with page.context.expect_page() as popup:
            page.get_by_role("link", name="methods / exp-1").click()
        popup.value.locator(".badge--pinned", has_text=pin[:12]).wait_for()
        popup.value.close()
        page.locator(".canvas-refs summary").click()
        page.reload()
        picker.click()
        if not methods.is_checked():
            raise RuntimeError("Repository visibility did not survive reload")
        methods.uncheck()
        page.locator(".canvas-card").first.wait_for(state="detached")
        methods.check()
        picker.click()
        page.locator(".canvas-card").nth(1).wait_for()
        # Exercise the actual React Flow hit area, including the background
        # above the cards. A drag here must pan without following the link.
        box = page.get_by_role("link", name="Activate repository methods")
        corner = {"x": 10, "y": 10}
        page.wait_for_function("""() => {
            const pane = document.querySelector('.react-flow').getBoundingClientRect()
            const boxes = [...document.querySelectorAll('.canvas-region')]
            return boxes.length === 2 && boxes.every(element => {
                const box = element.getBoundingClientRect()
                return box.top >= pane.top && box.bottom <= pane.bottom
            })
        }""")

        def hover_without_highlight(region):
            page.mouse.move(1, 1)
            style = """el => {
                const { backgroundColor, borderColor, outline } = getComputedStyle(el)
                return [backgroundColor, borderColor, outline,
                        getComputedStyle(el.querySelector('span')).textDecorationLine]
            }"""
            before = region.evaluate(style)
            region.hover(position=corner)
            if region.evaluate(style) != before:
                raise RuntimeError("Hovering must leave repository colors and outlines unchanged")

        hover_without_highlight(box)
        bounds = box.bounding_box()
        page.mouse.down()
        page.mouse.move(bounds["x"] + 38, bounds["y"] + 20, steps=6)
        page.mouse.up()
        if page.url != url + "repos/study" or box.bounding_box()["x"] <= bounds["x"] + 10:
            raise RuntimeError("Dragging a repository box should only pan the canvas")
        with page.expect_response(url + "api/graph?repo=methods"):
            box.click(position=corner)
        page.get_by_role("button", name="Repositories · methods active · 2 visible").wait_for()
        wait_for_focused_box(page, "methods", bounds["width"])
        active = page.get_by_role("button", name="Center repository methods")
        hover_without_highlight(active)
        origin = active.bounding_box()
        page.mouse.down()
        page.mouse.move(origin["x"] + 55, origin["y"] + 20, steps=6)
        page.mouse.up()
        if active.bounding_box()["x"] <= origin["x"] + 20:
            raise RuntimeError("Dragging the active box should still pan")
        active.click(position=corner)
        wait_for_focused_box(page, "methods", bounds["width"])
        with page.expect_response(url + "api/search?repo=methods"):
            page.get_by_role("searchbox").fill("type:file exp-1")
        page.get_by_role("searchbox").fill("")
        with page.expect_response(url + "api/heads?repo=methods"):
            page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        page.get_by_role("link", name="Activate repository study").press("Enter")
        picker.wait_for()
        wait_for_focused_box(page, "study", bounds["width"])
        page.get_by_role("button", name="Fit methods").click()
        page.locator(".canvas-card", has_text="methods / exp-1").click()
        page.locator(".inspector__meta", has_text=target.tips["exp-1"][:12]).first.wait_for()
        page.get_by_role("button", name="Repositories · methods active · 2 visible").wait_for()
        page.close()


def motion(page, zoom: bool) -> list[float]:
    x, y = page.evaluate("probe.point()")
    page.mouse.move(x, y)
    page.evaluate("probe.begin()")
    if zoom:
        # Zoom in first because large overviews can start at minimum zoom.
        for delta in (-24, 24):
            for _ in range(15):
                page.mouse.wheel(0, delta)
                page.wait_for_timeout(18)
    else:
        page.mouse.down()
        page.mouse.move(x + 160, y + 40, steps=25)
        page.mouse.move(x, y, steps=25)
        page.mouse.up()
    return page.evaluate("probe.end()")


def select(page, name: str) -> float:
    page.evaluate("id => probe.arm(id)", name)
    page.locator(f'.react-flow__node[data-id="{name}"] .exp-node').click()
    return page.evaluate("probe.result()")


def journal(page, name: str) -> None:
    toggle = page.locator(".files-toggle")
    if toggle.get_attribute("aria-expanded") == "false":
        toggle.click()
    page.locator('.file-panel .file-tree__file[title="experiment.md"]').click()
    page.locator("dialog.reader h1", has_text=f"Journal for {name}").wait_for()
    page.locator(".reader-back").click()
    page.locator("dialog.reader").wait_for(state="detached")
    if toggle.get_attribute("aria-expanded") == "true":
        toggle.click()


def process_times(session) -> dict[int, float]:
    rows = session.send("SystemInfo.getProcessInfo")["processInfo"]
    return {p["id"]: p["cpuTime"] for p in rows}


def idle(page, session, seconds: int, requests: Counter) -> dict:
    before = requests.copy()
    initial = process_times(session)
    start = time.monotonic()
    page.wait_for_timeout(seconds * 1000)
    final = process_times(session)
    elapsed = time.monotonic() - start
    cpu = sum(max(0, t - initial[pid]) for pid, t in final.items() if pid in initial)
    return {
        "seconds": elapsed,
        "cpu": 100 * cpu / elapsed,
        "requests": dict(requests - before),
    }


def run(browser, url: str, pair: tuple[str, str], args) -> dict:
    started = datetime.now(UTC).isoformat(timespec="seconds")
    requests = Counter()
    errors = []
    context = browser.new_context(viewport={"width": 1600, "height": 1000})
    page = context.new_page()
    page.set_default_timeout(15000)
    page.on("pageerror", lambda error: errors.append(str(error)))

    def response(item):
        path = urlsplit(item.url).path
        if path.startswith("/api/"):
            requests[path] += 1
        if item.status >= 400 and path != "/favicon.ico":
            errors.append(f"{path} returned HTTP {item.status}")

    page.on("response", response)
    page.add_init_script(path=HERE / "probe.js")
    cdp = context.new_cdp_session(page)
    system = browser.new_browser_cdp_session()
    page.goto(url, wait_until="domcontentloaded")
    startup = page.evaluate("probe.ready")
    page.locator(".graph-actions", has_text=f"{args.nodes} / {args.nodes} visible").wait_for()
    overview = page.locator(".exp-node").count()
    print(f"Graph ready in {startup:.0f} ms. Measuring idle work…", flush=True)
    idle_sample = idle(page, system, 6 if args.smoke else 30, requests)

    print(f"Panning and zooming the overview with {overview} mounted cards…", flush=True)
    pan = motion(page, False)
    zoom = motion(page, True)
    page.wait_for_timeout(350)

    print("Searching for siblings and switching between them…", flush=True)
    page.get_by_role("searchbox").fill("type:experiment Paired trial")
    page.locator('[data-result="experiment"]', has_text=pair[0]).click()
    page.locator(".inspector h2").wait_for()
    page.wait_for_timeout(450)  # Let the 220 ms fit and sidebar resize settle.
    selections = []
    for _ in range(2 if args.smoke else 6):
        for name in reversed(pair):
            selections.append(select(page, name))

    def sample():
        cdp.send("HeapProfiler.collectGarbage")
        return {
            "seconds": time.monotonic() - start,
            "mib": cdp.send("Runtime.getHeapUsage")["usedSize"] / MIB,
        }

    journal(page, pair[0])  # Warm lazy reader and Markdown imports before the baseline.
    start = time.monotonic()
    heap = [sample()]
    print("Cycling through committed journals and sampling retained heap…", flush=True)
    while True:
        for name in reversed(pair):
            select(page, name)
            journal(page, name)
        heap.append(sample())
        elapsed = heap[-1]["seconds"] - heap[0]["seconds"]
        if args.minutes:
            if elapsed >= args.minutes * 60:
                break
            page.wait_for_timeout(min(15000, (args.minutes * 60 - elapsed) * 1000))
        elif len(heap) >= (3 if args.smoke else 6):
            break
    if errors:
        raise RuntimeError("Explorer errors: " + ", ".join(errors[:5]))
    result = {
        "nodes": args.nodes,
        "started": started,
        "browser": browser.version,
        "platform": f"{platform.system()} {platform.machine()}",
        "headless": args.headless,
        "overview": overview,
        "focused": page.locator(".exp-node").count(),
        "startup": startup,
        "selection": selections,
        "pan": pan,
        "zoom": zoom,
        "idle": idle_sample,
        "heap": heap,
    }
    context.close()
    return result


def summarize(data: dict) -> dict:
    def fps(intervals):
        return 1000 / statistics.mean(intervals)

    heap = data["heap"]
    elapsed = heap[-1]["seconds"] - heap[0]["seconds"]
    return {
        "startup_ms": data["startup"],
        "selection_ms": statistics.median(data["selection"]),
        "pan_fps": fps(data["pan"]),
        "zoom_fps": fps(data["zoom"]),
        "idle_cpu_percent": data["idle"]["cpu"],
        "heap_mib": heap[0]["mib"],
        "growth_mib": heap[-1]["mib"] - heap[0]["mib"],
        "elapsed_seconds": elapsed,
    }


def save_report(data: dict, output: Path) -> Path:
    data["summary"] = summarize(data)
    raw = json.dumps(data, indent=2, allow_nan=False)
    template = (HERE / "report.html").read_text(encoding="utf-8")
    output.mkdir(parents=True, exist_ok=True)
    report = output / "index.html"
    (output / "results.json").write_text(raw + "\n", encoding="utf-8")
    report.write_text(template.replace("__DATA__", raw.replace("<", r"\u003c")), encoding="utf-8")
    return report


def chrome_path() -> str | None:
    for name in (
        "google-chrome",
        "chromium",
        "chromium-browser",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    ):
        if path := shutil.which(name):
            return path
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nodes", type=int, choices=[100, 500, 1000, 5000])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--smoke", action="store_true", help="Short functional check for CI")
    mode.add_argument("--minutes", type=int, choices=range(1, 61), metavar="1..60")
    parser.add_argument("--headless", action="store_true", help="Do not display browser windows")
    parser.add_argument("--chrome", help="Path to a Chrome or Chromium executable")
    parser.add_argument("--output", type=Path, default=HERE / "reports")
    args = parser.parse_args()
    args.nodes = args.nodes or (100 if args.smoke else 500)
    from playwright.sync_api import sync_playwright

    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as playwright:
        folder = Path(tmp)
        dist = folder / "dist"
        path = folder / "lab"
        executable = args.chrome or chrome_path()
        if not executable and not Path(playwright.chromium.executable_path).is_file():
            parser.error("Install Chrome or provide --chrome /path/to/chromium")
        browser = playwright.chromium.launch(
            executable_path=executable,
            headless=args.headless,
        )
        try:
            subprocess.run(
                ["npm", "run", "build", "--", "--outDir", str(dist)],
                cwd=FRONTEND,
                check=True,
                timeout=180,
            )
            print(f"Creating {args.nodes} temporary experiments…", flush=True)
            pair = fixture(path, args.nodes)
            with serve(path, dist) as url:
                data = run(browser, url, pair, args)
            if args.smoke:
                check_canvas(browser, folder, dist)
            report = save_report(data, args.output.resolve())
            print(json.dumps(data["summary"], indent=2))
            print(f"Report written to {report}")
            # Smoke-test the offline report and its controls in the same browser.
            page = browser.new_page()
            page.goto(report.as_uri())
            for series in ("Pan", "Zoom", "Heap", "Selection"):
                page.get_by_role("button", name=series, exact=True).click()
                page.locator("#detail", has_text=series).wait_for()
                page.locator("#plot svg #point").wait_for()
            page.locator("#cursor").press("Home")
            page.locator("#sample", has_text="Sample 1 ·").wait_for()
            with page.expect_download() as download:
                page.locator("#save").click()
            if json.loads(download.value.path().read_text(encoding="utf-8")) != data:
                raise RuntimeError("Report export did not match the recorded samples")
        finally:
            browser.close()
    if not args.headless:
        webbrowser.open(report.as_uri())


if __name__ == "__main__":
    main()
