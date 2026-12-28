// The buttons, the legend and the numbers next to the picture. See thesis/visualize.py.
const Zones = (() => {
    const groups = [
        ["kind", "Zones", [["stripes", "Stripes"], ["kmedoids", "K-medoids"]]],
        ["sides", "Side links", [["grid", "Fixed grid"], ["nearest", "Nearest"]]],
        ["mode", "Routing", [["segment", "Segment"], ["segment-direct", "Segment-direct"]]],
        ["broken", "Broken links", [["0", "None"], ["15", "15%"], ["30", "30%"]]],
        ["links", "Show links", [["none", "Off"], ["between", "Between zones"], ["all", "All"]]],
    ];
    // Numbers with a - and a + button: name, title, smallest, largest
    const numbers = [["zones", "Number of zones", 2, 12], ["borders", "Border satellites per border", 1, 8]];
    const LETTERS = "ABCDEFGHIJKL";
    // As far apart as possible, also for colour-blind people. Twelve colours stay hard to tell apart, so a click on a
    // zone in the legend shows only that zone in colour
    const colours = ["#338ced", "#e76624", "#00a888", "#993399", "#ff99dd", "#5533ff", "#bb0033", "#77dd99", "#ff9900",
        "#bbddff", "#ff33dd", "#337777"];
    const dot = (z) => `<i style="background:${colours[z]}"></i>`;
    const trips = ["New York to Santiago", "Delft to Sydney", "Sydney to New York", "Los Angeles to Santiago",   // as PAIRS
        "Nairobi to Tokyo", "Santiago to Tokyo"];                                                                // in zone_runner.py
    const choice = { kind: "stripes", zones: "3", sides: "grid", borders: "4", broken: "15", links: "none", mode: "segment", trip: "0" };
    for (const [key, value] of new URLSearchParams(location.search)) if (key in choice) choice[key] = value;
    for (const [key, , options] of groups) if (!options.some((o) => o[0] === choice[key])) choice[key] = options[0][0];
    const fit = (key, value) => {  // a whole number within the limits, or else what we had
        const [, , least, most] = numbers.find((n) => n[0] === key), n = Math.round(Number(value));
        return value !== "" && Number.isFinite(n) ? String(Math.min(most, Math.max(least, n))) : null;
    };
    for (const [key] of numbers) choice[key] = fit(key, choice[key]) ?? { zones: "3", borders: "4" }[key];
    if (!trips[choice.trip]) choice.trip = "0";
    let worker = null, only = null, waiting;  // only: the zone chosen in the legend

    const panel = document.getElementById("control-panel");
    const box = document.createElement("div");
    box.id = "zones";
    const fields = groups.map(([key, title, options]) => `<fieldset><legend>${title}</legend><div class="pick">${
        options.map(([value, label]) => `<label><input type="radio" name="${key}" value="${value}" ${
            choice[key] === value ? "checked" : ""}><span>${label}</span></label>`).join("")}</div></fieldset>`);
    fields.splice(1, 0, ...numbers.map(([key, title, least, most]) => `<div class="number"><label for="n-${key}">${title}</label>
        <button type="button" data-step="-1" data-for="${key}" aria-label="${title}: one less">−</button><input id="n-${key}" name="${
        key}" type="number" min="${least}" max="${most}" value="${choice[key]}"><button type="button" data-step="1" data-for="${
        key}" aria-label="${title}: one more">+</button></div>`));
    box.innerHTML = fields.join("") + `<label class="trip">Message<select name="trip">${trips.map((t, i) =>
            `<option value="${i}" ${choice.trip == i ? "selected" : ""}>${t}</option>`).join("")}</select></label>`;
    panel.prepend(box);

    const diamond = '<svg width="20" height="20" viewBox="-10 -10 20 20"><path d="M0-9L9 0L0 9L-9 0Z" fill="#fff"/>'
        + '<path d="M0-7L-7 0L0 7Z" fill="var(--a)"/><path d="M0-7L7 0L0 7Z" fill="var(--b)"/></svg>';
    const line = (style) => `<svg width="28" height="10"><path d="M1 5H27" ${style}/></svg>`;
    const side = document.createElement("div");
    side.id = "legend";
    side.innerHTML = '<div id="zone-names"></div>'
        + `<div>${diamond}Border satellite, in the colours of its two zones</div>`
        + `<div>${line('stroke="#a9b8cc" stroke-width="1.5" opacity=".6"')}Link inside a zone</div>`
        + `<div>${line('stroke="#fff" stroke-width="2.5"')}Link between zones</div>`
        + `<div>${line('stroke="#ff8f8f" stroke-width="1.5" stroke-dasharray="8 10"')}Broken link</div>`
        + `<div>${line('stroke="#ffe14d" stroke-width="4"')}Route of the message</div>`
        + `<div>${line('stroke="#fff" stroke-width="4" stroke-dasharray="0 7" stroke-linecap="round"')}Asks a border satellite</div>`
        + '<div id="results"></div>';
    document.body.append(side);
    const chosen = document.createElement("div");
    chosen.id = "chosen";
    document.body.append(chosen);
    let shown = null, named = null;

    const send = () => {
        const type = "choose";
        worker?.postMessage({ type, mode: choice.mode, trip: choice.trip });
    };
    const buttons = () => box.querySelectorAll("[data-step]").forEach((b) => {
        b.disabled = fit(b.dataset.for, Number(choice[b.dataset.for]) + Number(b.dataset.step)) === choice[b.dataset.for];
    });
    const change = (name, value, wait = 0) => {
        if (choice[name] === value) return;
        choice[name] = value;
        if (name === "zones" || name === "kind") only = null;
        buttons();
        history.replaceState(null, "", "?" + new URLSearchParams(choice));
        // New zones or links need a new simulation. Another message or routing does not
        if (["mode", "trip"].includes(name)) send();
        else if (name !== "links") {
            clearTimeout(waiting);  // several clicks on + make one new simulation
            waiting = setTimeout(() => { if (worker) document.getElementById("start-btn").click(); }, wait);
        }
    };
    box.addEventListener("change", ({ target }) => {
        const number = target.type === "number";
        const value = number ? fit(target.name, target.value) ?? choice[target.name] : target.value;
        target.value = value;
        change(target.name, value, number ? 400 : 0);
    });
    box.addEventListener("click", ({ target }) => {
        if (!target.dataset.step) return;
        const name = target.dataset.for, value = fit(name, Number(choice[name]) + Number(target.dataset.step));
        document.getElementById(`n-${name}`).value = value;
        change(name, value, 400);
    });
    buttons();

    const results = document.getElementById("results"), names = document.getElementById("zone-names");
    names.addEventListener("click", ({ target }) => {
        const z = target.closest("button")?.dataset.zone;
        if (z !== undefined) only = only === Number(z) ? null : Number(z);
        for (const b of names.children) b.setAttribute("aria-pressed", Number(b.dataset.zone) === only);
    });
    const row = (mode, r, chosen) => {
        const asks = r.asks.map(([from, border, ms, ok]) =>
            `Satellite ${from} asks border satellite ${border}: ${ok ? `${ms} ms of waiting` : `no answer, ${ms} ms lost`}.`);
        const through = r.through.length ? `through border satellite ${r.through.join(", ")}` : "through no border satellite";
        return `<div class="${chosen ? "chosen" : ""}"><b>${mode === "segment" ? "Segment" : "Segment-direct"}: ${
            r.problem ? r.problem : `${r.ms} ms`}</b>${r.hops} hops, zones ${r.zones.split("").join(" → ")}, ${through}. ${asks.join(" ")}</div>`;
    };
    const network = () => [choice.kind, choice.zones, choice.sides, choice.borders, choice.broken].join("/");
    return {
        preset: () => [network(), choice.mode, choice.trip].join("/"),
        links: () => choice.links,
        colours,
        only: () => only,  // the one zone to show in colour, or null
        // The renderer calls this every frame, so only touch the page if something changed
        showChosen: (s, links) => {
            const zone = (z) => `${dot(z)}${LETTERS[z]}`;
            const html = !s ? "Click a satellite to see its links." : `<b>Satellite ${s.n}</b> zone ${zone(s.zone)}, orbit ${s.orbit}${
                s.borders.length ? `<p>Border satellite: knows the broken links of zones ${[...new Set(s.borders)].map((z) => LETTERS[z]).join(" and ")}.</p>` : ""}
                <table><tr><th>Link to</th><th>Zone</th><th>Kind</th><th>Distance</th><th>Delay</th></tr>${
                links.sort((a, b) => b.sameOrbit - a.sameOrbit || a.other - b.other).map((l) => `<tr class="${l.broken ? "broken" : ""}"><td>${l.other}</td><td>${zone(l.zone)}</td><td>${
                    l.sameOrbit ? "own orbit" : "side"}${l.broken ? ", broken" : ""}</td><td>${Math.round(l.km / 10) * 10} km</td><td>${l.ms.toFixed(1)} ms</td></tr>`).join("")}</table>`;
            if (html !== shown) chosen.innerHTML = shown = html;
        },
        attach: (w) => { worker = w; },
        show: (state) => {
            const info = JSON.parse(state.info);
            if (info.network !== network()) return;  // still from before the last change
            document.getElementById("preset-name").textContent = `${choice.kind === "stripes" ? "Stripes" : "K-medoids"}, ${
                choice.sides === "grid" ? "fixed grid" : "nearest side links"}`;
            document.getElementById("status-text").textContent = "Running thesis/leo";
            const list = info.sizes.map((n, z) => `<button type="button" data-zone="${z}" title="Show only this zone in colour" aria-pressed="${
                z === only}">${dot(z)}${info.sizes.length > 4 ? "" : "Zone "}${LETTERS[z]}, ${n}</button>`).join("");
            if (list !== named) names.innerHTML = named = list;  // only if it changed, or a click could get lost
            results.innerHTML = Object.entries(info.results).map(([m, r]) => row(m, r, m === info.mode)).join("")
                + `<p>${info.border_sats} border satellites on ${info.borders} border${info.borders === 1 ? "" : "s"}${
                    info.border_sats < info.borders * choice.borders ? ". Some borders have too few satellites for the chosen number" : ""}. ${info.between} links between zones, ${info.between_same_orbit} of them inside an orbit. `
                + `Border satellites replaced since the start: ${info.new_borders}.</p><p>One message at this moment, one way. Not a measurement.</p>`;
        },
    };
})();
