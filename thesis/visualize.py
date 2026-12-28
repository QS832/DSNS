"""Zones and border satellites in the DSNS web visualizer.

    .venv/bin/python thesis/visualize.py              # then open the address it prints. Ctrl+C stops it
    .venv/bin/python thesis/visualize.py --seed 1     # another orbital start, so other zones

DSNS's web visualizer runs Python in the browser (Pyodide) and draws with Three.js. It knows satellites and links, but
no zones. We use it as it is: DSNS's own launcher makes a temporary copy of the site, and only that copy gets our
additions. Nothing in src/dsns/ changes.

  web/zone_runner.py     the simulation: DSNS's WebRunner with our LeoNetwork, zones, border satellites and routing
  web/zone-renderer.js   the drawing: DSNS's WebRenderer with colours, diamonds and a route
  web/zones.js, .css     the buttons and the legend

The browser needs internet: it loads Pyodide and Three.js, as DSNS's visualizer always does.
"""
import argparse
import functools
import http.server
import importlib.util
import json
import shutil
import zipfile
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def replace(path, *changes):
    """Change a file of the copy. Stops if DSNS's text is different from what we expect."""
    text = path.read_text(encoding="utf-8")
    for old, new in changes:
        if text.count(old) != 1:
            raise SystemExit(f"{path.name}: expected this once, found it {text.count(old)} times. New DSNS version?\n{old}")
        text = text.replace(old, new)
    path.write_text(text, encoding="utf-8")


def build(seed):
    """DSNS's site in a temporary folder, with our additions."""
    launcher = load("dsns_launcher", HERE.parent / "examples" / "web-visualizer-launch.py")
    site = Path(launcher.build_site("walker", 10.0, 1e-6, 1e-10, 333.0))
    yanev = load("yanev", HERE / "05_yanev.py")
    start = yanev.orbital_start(SimpleNamespace(start=None), seed)

    with zipfile.ZipFile(site / "dsns.zip", "a", zipfile.ZIP_DEFLATED) as code:
        code.write(HERE / "05_yanev.py", "05_yanev.py")
        code.write(HERE / "web" / "zone_runner.py", "zone_runner.py")
        for file in sorted((HERE / "leo").glob("*.py")):
            code.write(file, f"leo/{file.name}")
        code.writestr("zone_settings.json", json.dumps({"seed": seed, "start": start}))
    for name, folder in (("zone-renderer.js", "js"), ("zones.js", "js"), ("zones.css", "css")):
        shutil.copy2(HERE / "web" / name, site / folder)

    replace(site / "index.html",
            ("<title>DSNS Web Visualizer</title>", "<title>Zones in the DSNS web visualizer</title>"),
            ('<link rel="stylesheet" href="css/style.css">',
             '<link rel="stylesheet" href="css/style.css">\n    <link rel="stylesheet" href="css/zones.css">'),
            ('<script type="module" src="js/main.js">', '<script src="js/zones.js"></script>\n    '
             '<script type="module" src="js/main.js">'))
    replace(site / "js" / "main.js",
            ("const DEFAULT_TIME_SCALE = 100.0;", "const DEFAULT_TIME_SCALE = 10.0;"),
            ('from "./renderer.js"', 'from "./zone-renderer.js"'),
            ("preset: presetSelect.value,", "preset: Zones.preset(),"),   # our choices, instead of a DSNS preset
            ("    if (urlPreset) {\n        spawnWorker", "    {\n        spawnWorker"),  # always start by itself
            ("    autoFrameCamera(state);\n", "    Zones.attach(worker);\n    Zones.show(state);\n"),
            ("    if (!renderer) return;\n\n    if (!stateB) {", "    if (!renderer) return;\n    Zones.show(state);\n\n    if (!stateB) {"))
    replace(site / "js" / "worker.js",
            ('await pyodide.loadPackage(["numpy", "micropip"]);', 'await pyodide.loadPackage(["numpy", "scipy", "tqdm", "micropip"]);'),
            ("import sys, types\n", "import sys, types, scipy\n"),        # the real scipy: k-medoids needs it
            ("from dsns.web_visualizer.runner import WebRunner, PRESETS", "from zone_runner import ZoneRunner as WebRunner"))
    with open(site / "js" / "worker.js", "a", encoding="utf-8") as worker:
        worker.write("""
// Added by thesis/visualize.py: another message or routing, without starting the simulation again.
self.addEventListener("message", (event) => {
    if (event.data.type !== "choose" || !runner) return;
    runner.choose(event.data.mode, event.data.trip);
    const state = runner.step(simTime);
    self.postMessage({ type: "state", data: state.toJs({ depth: 4, dict_converter: Object.fromEntries }) });
    state.destroy();
});
""")
    replace(site / "js" / "worker.js", ('            console.warn("Unknown worker message type:", msg.type);', ""))
    return site


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass  # not a line for every file


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--seed", type=int, default=0, help="chooses the orbital start and the broken links")
    parser.add_argument("--port", type=int, default=8001, help="DSNS's own launcher uses 8000")
    args = parser.parse_args()
    site = build(args.seed)
    try:
        handler = functools.partial(Quiet, directory=str(site))
        # Only for this computer. DSNS's own launcher also answers others on the network
        with http.server.ThreadingHTTPServer(("127.0.0.1", args.port), handler) as server:
            print(f"Open http://localhost:{args.port}/   (Ctrl+C stops it)", flush=True)
            server.serve_forever()
    except OSError as problem:
        raise SystemExit(f"Port {args.port} does not work ({problem.strerror}). Try another one with --port")
    except KeyboardInterrupt:
        print()
    finally:
        shutil.rmtree(site)  # the temporary copy


if __name__ == "__main__":
    main()
