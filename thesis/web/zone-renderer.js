// DSNS's WebRenderer, with zones, border satellites and one message. See thesis/visualize.py.
// DSNS draws all satellites in one colour and all links in one colour. The camera, the stars, the light, the Earth and
// the movement between two steps are still DSNS's own.
import * as THREE from "three";
import WebRenderer from "./renderer.js";

const ZONES = Zones.colours.map((c) => new THREE.Color(c)), GREY = new THREE.Color("#4a5160");
const WHITE = new THREE.Color("#ffffff"), YELLOW = new THREE.Color("#ffe14d");
const LINK_COLOURS = ["#a9b8cc", "#ffffff", "#ff8f8f"].map((c) => new THREE.Color(c));  // inside a zone, between, broken
const LIGHT = 299792.458;  // km/s
const DOT = 0.05, DIAMOND = 0.17, STATION = 0.09;
const MAX_LINKS = 6000, MAX_BORDERS = 1024, MAX_HOPS = 200, MAX_DASHES = 400;

const flat = (color, more = {}) => new THREE.MeshBasicMaterial({ color, fog: false, ...more });

export default class ZoneRenderer extends WebRenderer {
    _many(geometry, material, count) {
        const mesh = new THREE.InstancedMesh(geometry, material, count);
        mesh.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
        mesh.frustumCulled = false;
        mesh.count = 0;
        this.extra.add(mesh);
        return mesh;
    }

    _lines(color, opacity) {
        const geometry = new THREE.BufferGeometry();
        geometry.setAttribute("position", new THREE.BufferAttribute(new Float32Array(MAX_LINKS * 6), 3));
        const lines = new THREE.LineSegments(geometry,
            new THREE.LineBasicMaterial({ color, opacity, transparent: true, depthWrite: false, fog: false }));
        lines.frustumCulled = false;
        this.extra.add(lines);
        return lines;
    }

    _buildSatellites(state) {
        if (this.extra) this.rootGroup.remove(this.extra);
        this.extra = new THREE.Group();
        this.rootGroup.add(this.extra);
        this.dummy = new THREE.Object3D();
        this.dots = this._many(new THREE.SphereGeometry(1, 10, 8), flat("#ffffff"), state.num_sats);
        this.satInstancedMesh = this.dots;  // DSNS's own code looks for this name

        const half = (side) => {
            const shape = new THREE.Shape();
            shape.moveTo(0, 1); shape.lineTo(side, 0); shape.lineTo(0, -1); shape.closePath();
            return new THREE.ShapeGeometry(shape);
        };
        const both = { side: THREE.DoubleSide };
        this.edge = this._many(new THREE.CircleGeometry(1, 4), flat("#ffffff", both), MAX_BORDERS);
        this.halves = [half(-1), half(1)].map((g) => this._many(g, flat("#ffffff", both), MAX_BORDERS));
        this.route = this._many(new THREE.CylinderGeometry(1, 1, 1, 8), flat(YELLOW), MAX_HOPS);
        this.dashes = this._many(new THREE.SphereGeometry(1, 8, 6), flat("#ffffff"), MAX_DASHES);
        this.ownLinks = this._many(new THREE.CylinderGeometry(1, 1, 1, 8), flat("#ffffff"), 64);
        this.ring = this._many(new THREE.RingGeometry(0.8, 1, 32), flat("#ffffff", both), 1);
        this.cubes = this._many(new THREE.BoxGeometry(1, 1, 1), flat("#ffffff"), 64);
        this.labels = [];
    }

    _buildLinks() {
        this.linkSets = [this._lines("#8fa3bd", 0.3), this._lines("#ffffff", 0.95), this._lines("#ff8f8f", 0.5)];
        // DSNS's rebuildFromState cleans these two up
        this.islLineSegments = this.linkSets[0];
        this.illLineSegments = this.linkSets[1];
    }

    _buildPlanets(state) {
        super._buildPlanets(state);
        for (const mesh of this.planetMeshes) mesh.material.color.set("#8a8a8a");  // darker, so that zones stand out
    }

    updateSatellites(positions) {
        this.now = positions;
    }

    lerpSatellites(before, after, alpha) {
        if (!this.between || this.between.length !== after.length) this.between = new Float32Array(after.length);
        for (let i = 0; i < after.length; i++) this.between[i] = before[i] * (1 - alpha) + after[i] * alpha;
        this.now = this.between;
    }

    _info(state) {
        if (this.infoText !== state.info) [this.infoText, this.info] = [state.info, JSON.parse(state.info)];
        return this.info;
    }

    _at(n) {
        return new THREE.Vector3(this.now[n * 3], this.now[n * 3 + 1], this.now[n * 3 + 2]);
    }

    /** Put instance i of a mesh somewhere. */
    _put(mesh, i, position, size, color, turn) {
        const d = this.dummy;
        d.position.copy(position);
        d.scale.setScalar(size);
        if (turn) d.quaternion.copy(turn); else d.quaternion.identity();
        d.updateMatrix();
        mesh.setMatrixAt(i, d.matrix);
        if (color) mesh.setColorAt(i, color);
    }

    _done(mesh, count) {
        mesh.count = count;
        mesh.instanceMatrix.needsUpdate = true;
        if (mesh.instanceColor) mesh.instanceColor.needsUpdate = true;
    }

    /** DSNS calls this every frame, after the satellites have moved. */
    updateLinks(state) {
        if (!state.zone) return;
        this._lookAtRoute(state);
        this.zones = state.zone;
        this._drawLinks(state);
        const onRoute = new Set(state.route), asked = new Set();
        for (let i = 1; i < state.asks.length; i += 2) asked.add(state.asks[i]);
        const isBorder = new Set();
        for (let i = 0; i < state.borders.length; i += 3) isBorder.add(state.borders[i]);

        const only = Zones.only(), colour = (zone) => (only === null || zone === only ? ZONES[zone] : GREY);
        let dots = 0, cubes = 0;
        for (let n = 0; n < state.num_sats; n++) {
            const zone = state.zone[n];
            if (zone < 0) this._put(this.cubes, cubes++, this._at(n), onRoute.has(n) ? STATION * 1.6 : STATION);
            else if (!isBorder.has(n)) this._put(this.dots, dots++, this._at(n), onRoute.has(n) ? DOT * 1.6 : DOT, colour(zone));
        }
        this._done(this.dots, dots);
        this._done(this.cubes, cubes);

        // Diamonds always face the viewer
        const face = this.rootGroup.quaternion.clone().invert().multiply(this.camera.quaternion);
        const towards = new THREE.Vector3(0, 0, 1).applyQuaternion(face);
        const diamond = DIAMOND * Math.min(1, Math.max(0.6, Math.sqrt(100 / state.borders.length)));  // smaller if there are many
        let k = 0;
        for (let i = 0; i < state.borders.length && k < MAX_BORDERS; i += 3, k++) {
            const [n, a, b] = [state.borders[i], state.borders[i + 1], state.borders[i + 2]];
            const used = onRoute.has(n) || asked.has(n), size = used ? diamond * 1.45 : diamond, place = this._at(n);
            this._put(this.edge, k, place, size * (used ? 1.4 : 1.25), used ? YELLOW : WHITE, face);
            place.addScaledVector(towards, 0.02);
            this._put(this.halves[0], k, place, size, colour(a), face);
            this._put(this.halves[1], k, place, size, colour(b), face);
        }
        for (const mesh of [this.edge, ...this.halves]) this._done(mesh, k);
        this._drawMessage(state);
        this._drawChosen(state, face);
    }

    /** The satellite that was clicked: a ring, and its own links. Drawn every frame, so they move and change live. */
    _drawChosen(state, face) {
        const n = this.chosen, own = [];
        let parts = 0;
        if (n !== undefined && n < state.num_sats && state.zone[n] >= 0) {
            const here = this._at(n), perOrbit = this._info(state).per_orbit, orbit = (s) => Math.floor(s / perOrbit);
            for (let i = 0; i < state.num_isls; i++) {
                const a = state.isls[i * 2], b = state.isls[i * 2 + 1];
                if (a !== n && b !== n) continue;
                const other = a === n ? b : a, kind = state.link_kind[i], there = this._at(other);
                const km = here.distanceTo(there) / this.spaceScale / 1000;
                own.push({ other, km, ms: km / LIGHT * 1000, sameOrbit: orbit(other) === orbit(n), zone: state.zone[other],
                    broken: kind === 2 });
                for (const [from, until] of kind === 2 ? [[0, 0.35], [0.65, 1]] : [[0, 1]]) {
                    this._bar(this.ownLinks, parts, here.clone().lerp(there, from), here.clone().lerp(there, until), 0.02);
                    this.ownLinks.setColorAt(parts++, LINK_COLOURS[kind]);
                }
            }
            this._put(this.ring, 0, here, 0.3, WHITE, face);
        }
        this._done(this.ownLinks, parts);
        this._done(this.ring, own.length || parts ? 1 : 0);
        const zones = [];
        for (let i = 0; i < state.borders.length; i += 3) if (state.borders[i] === n) zones.push(state.borders[i + 1], state.borders[i + 2]);
        const satellite = own.length ? { n, zone: state.zone[n], orbit: Math.floor(n / this._info(state).per_orbit), borders: zones } : null;
        Zones.showChosen(satellite, own);
    }

    /** A straight bar between two places. */
    _bar(mesh, i, a, b, thickness) {
        const d = this.dummy, along = b.clone().sub(a);
        d.position.copy(a).add(b).multiplyScalar(0.5);
        d.scale.set(thickness, along.length(), thickness);
        d.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), along.normalize());
        d.updateMatrix();
        mesh.setMatrixAt(i, d.matrix);
    }

    async loadControls() {
        await super.loadControls();
        // A click chooses a satellite. Dragging still turns the Earth
        let down = null;
        this.canvas.addEventListener("pointerdown", (e) => { down = [e.clientX, e.clientY]; });
        this.canvas.addEventListener("pointerup", (e) => {
            if (down && Math.hypot(e.clientX - down[0], e.clientY - down[1]) < 5) this.chosen = this._satelliteAt(e);
            down = null;
        });
        this.canvas.addEventListener("pointermove", (e) => {
            if (!e.buttons) this.canvas.style.cursor = this._satelliteAt(e) === undefined ? "" : "pointer";
        });
        document.addEventListener("keydown", (e) => { if (e.key === "Escape") this.chosen = undefined; });
    }

    /** The satellite closest to the mouse, if it is close enough and not behind the Earth. */
    _satelliteAt(event) {
        const box = this.canvas.getBoundingClientRect(), eye = this.camera.position, earth = this.planets[0].radius;
        const zone = this.zones, ray = new THREE.Ray(eye.clone()), globe = new THREE.Sphere(new THREE.Vector3(), earth);
        let best = 24, found;
        for (let n = 0; zone && n < zone.length; n++) {
            if (zone[n] < 0) continue;
            const place = this._at(n).applyMatrix4(this.rootGroup.matrixWorld), screen = place.clone().project(this.camera);
            const away = Math.hypot((screen.x + 1) / 2 * box.width + box.left - event.clientX,
                (1 - screen.y) / 2 * box.height + box.top - event.clientY);
            if (away >= best) continue;
            ray.direction.copy(place).sub(eye).normalize();
            const hit = ray.intersectSphere(globe, new THREE.Vector3());
            if (hit && hit.distanceTo(eye) < place.distanceTo(eye)) continue;
            [best, found] = [away, n];
        }
        return found;
    }

    _drawLinks(state) {
        const show = Zones.links();  // "none", "between" (zones) or "all"
        this.linkSets.forEach((l, kind) => { l.visible = show === "all" || (show === "between" && kind === 1); });
        if (show === "none") return;
        const out = this.linkSets.map((l) => l.geometry.attributes.position.array), used = [0, 0, 0], p = this.now;
        for (let i = 0; i < state.num_isls; i++) {
            const a = state.isls[i * 2] * 3, b = state.isls[i * 2 + 1] * 3, kind = state.link_kind[i], to = out[kind];
            // A broken link is drawn with a gap in the middle
            for (const [from, until] of kind === 2 ? [[0, 0.3], [0.7, 1]] : [[0, 1]]) {
                for (const f of [from, until]) for (let c = 0; c < 3; c++) to[used[kind]++] = p[a + c] + (p[b + c] - p[a + c]) * f;
            }
        }
        this.linkSets.forEach((l, i) => {
            l.geometry.setDrawRange(0, used[i] / 3);
            l.geometry.attributes.position.needsUpdate = true;
        });
    }

    _drawMessage(state) {
        let hops = 0;
        for (let i = 0; i + 1 < state.route.length && hops < MAX_HOPS; i++, hops++) {
            this._bar(this.route, hops, this._at(state.route[i]), this._at(state.route[i + 1]), 0.028);
        }
        this._done(this.route, hops);

        // The question: dots from the satellite that asks to the border satellite, along the curve of the Earth
        let dashes = 0;
        for (let i = 0; i < state.asks.length; i += 2) {
            const a = this._at(state.asks[i]), b = this._at(state.asks[i + 1]), radius = a.length() * 1.012;
            const steps = Math.max(2, Math.ceil(a.angleTo(b) * a.length() / 0.16));
            for (let s = 1; s < steps && dashes < MAX_DASHES; s++) {
                const place = a.clone().lerp(b, s / steps);
                this._put(this.dashes, dashes++, place.setLength(radius), 0.03);
            }
        }
        this._done(this.dashes, dashes);

        const info = this._info(state), [from, to] = info.trip, names = [from, to].join();
        if (this.labelled !== names || !this.labels.length) {
            for (const l of this.labels) this.extra.remove(l);
            this.labels = [from, to].map((name) => this._label(name));
            this.labelled = names;
        }
        const ends = [from, to].map((name) => info.stations.find((s) => s[1] === name)[0]);
        ends.forEach((n, i) => this.labels[i].position.copy(this._at(n)).multiplyScalar(1.13));
    }

    _label(text) {
        const canvas = document.createElement("canvas"), g = canvas.getContext("2d");
        canvas.width = 512; canvas.height = 96;
        g.font = "600 56px system-ui, sans-serif";
        g.textAlign = "center"; g.textBaseline = "middle";
        g.lineWidth = 12; g.lineJoin = "round"; g.strokeStyle = "#050510";
        g.strokeText(text, 256, 48);
        g.fillStyle = "#ffffff"; g.fillText(text, 256, 48);
        const sprite = new THREE.Sprite(new THREE.SpriteMaterial({
            map: new THREE.CanvasTexture(canvas), fog: false, depthWrite: false }));
        sprite.scale.set(3.2, 0.6, 1);
        this.extra.add(sprite);
        return sprite;
    }

    updateUI(state, dt, frameCount) {
        super.updateUI(state, dt, frameCount);
        const satellites = state.num_sats - this._info(state).stations.length;  // DSNS counts ground stations too
        document.getElementById("sat-count").textContent = `Satellites: ${satellites}`;
    }

    /** Turn the camera to the middle of the route, if the message is a new one. */
    _lookAtRoute(state) {
        const names = this._info(state).trip.join();
        if (this.lookedAt === names) return;
        this.lookedAt = names;
        const middle = this._at(state.route[0]).normalize().add(this._at(state.route[state.route.length - 1]).normalize());
        if (middle.length() < 0.1) middle.add(new THREE.Vector3(0, 0, 1));
        this.rootGroup.updateMatrixWorld();
        this.camera.position.copy(middle.applyQuaternion(this.rootGroup.quaternion).setLength(20));
        this.controls?.update();
    }
}
