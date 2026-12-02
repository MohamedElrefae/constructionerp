"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const BOQ_ITEM_JS_PATH = path.resolve(
	__dirname,
	"..",
	"construction",
	"doctype",
	"boq_item",
	"boq_item.js"
);

class FakeElement {
	constructor(tag) {
		this.tagName = String(tag || "div").toUpperCase();
		this.className = "";
		this.style = {};
		this.attributes = Object.create(null);
		this.children = [];
		this.parentNode = null;
		this._text = "";
		this.listeners = Object.create(null);
	}
	set textContent(v) {
		this._text = String(v == null ? "" : v);
	}
	get textContent() {
		if (this.children.length === 0) return this._text;
		return this._text + this.children.map((c) => c.textContent).join(" ");
	}
	get childNodes() {
		return this.children;
	}
	get nextSibling() {
		if (!this.parentNode) return null;
		const idx = this.parentNode.children.indexOf(this);
		return idx >= 0 && idx + 1 < this.parentNode.children.length
			? this.parentNode.children[idx + 1]
			: null;
	}
	setAttribute(name, val) {
		this.attributes[name] = String(val);
	}
	getAttribute(name) {
		return this.attributes[name];
	}
	appendChild(child) {
		child.parentNode = this;
		this.children.push(child);
		return child;
	}
	insertBefore(child, ref) {
		child.parentNode = this;
		if (!ref) {
			this.children.push(child);
			return child;
		}
		const idx = this.children.indexOf(ref);
		if (idx < 0) this.children.push(child);
		else this.children.splice(idx, 0, child);
		return child;
	}
	remove() {
		if (!this.parentNode) return;
		const idx = this.parentNode.children.indexOf(this);
		if (idx >= 0) this.parentNode.children.splice(idx, 1);
		this.parentNode = null;
	}
	addEventListener(type, fn) {
		(this.listeners[type] = this.listeners[type] || []).push(fn);
	}
	click() {
		(this.listeners.click || []).forEach((fn) => fn());
	}
	_matches(sel) {
		if (sel.startsWith(".")) {
			const cls = sel.slice(1).split("[")[0];
			const hasClass = this.className.split(/\s+/).includes(cls);
			const attrMatch = sel.match(/\[([^=]+)="([^"]+)"\]/);
			if (!attrMatch) return hasClass;
			return hasClass && this.attributes[attrMatch[1]] === attrMatch[2];
		}
		const attrMatch = sel.match(/^\[([^=]+)="([^"]+)"\]$/);
		if (attrMatch) return this.attributes[attrMatch[1]] === attrMatch[2];
		return false;
	}
	querySelectorAll(sel) {
		const out = [];
		const walk = (node) => {
			for (const c of node.children) {
				if (c._matches(sel)) out.push(c);
				walk(c);
			}
		};
		walk(this);
		return out;
	}
	querySelector(sel) {
		return this.querySelectorAll(sel)[0] || null;
	}
}

function loadBoqItemHandlers(frappeCallStub) {
	const handlers = {};
	const documentStub = {
		createElement: (tag) => new FakeElement(tag),
		querySelector: () => null,
	};
	const jqStub = () => ({
		length: 0,
		find: () => ({ first: () => ({ length: 0, find: () => ({ remove() {} }), append() {} }) }),
		toggleClass() {},
	});
	const frappeStub = {
		boot: { enable_boq_cascade_filtering: "Off" },
		user: { has_role: (r) => r === "Project Manager" },
		ui: {
			form: {
				on(dt, map) {
					handlers[dt] = map;
				},
			},
		},
		db: { get_value: () => Promise.resolve({ message: { project: "PROJ-0001" } }) },
		call: frappeCallStub || (() => {}),
		model: {
			with_doctype(_dt, cb) {
				cb();
			},
			get_new_doc: (dt) => ({ doctype: dt, name: "new-spr-1", lines: [] }),
			add_child: (doc, dt, field) => {
				const row = { doctype: dt };
				doc[field].push(row);
				return row;
			},
		},
		set_route() {},
	};

	const ctx = vm.createContext({
		window: {},
		document: documentStub,
		$: jqStub,
		__: (s) => s,
		frappe: frappeStub,
		setTimeout: () => 0,
	});
	const source = fs.readFileSync(BOQ_ITEM_JS_PATH, "utf8");
	vm.runInContext(source, ctx, { filename: BOQ_ITEM_JS_PATH });
	return { handlers, frappeStub };
}

function makeMockFrm(planningState) {
	const section = new FakeElement("div");
	const qtyHost = new FakeElement("div");
	const locHost = new FakeElement("div");
	section.appendChild(qtyHost);
	section.appendChild(locHost);
	const buttons = [];
	const frm = {
		doc: {
			name: "BOQI-TEST-1",
			boq_header: "BOQ-TEST-1",
			structure: "STR-TEST-1",
			unit: "m3",
			quantity: 100,
			__onload: { planning_state: planningState },
		},
		perm: [{ write: 1 }],
		fields_dict: {
			quantity: { $wrapper: [qtyHost] },
			planned_execution_node: { $wrapper: [locHost] },
			structure: { df: {}, set_description() {} },
		},
		dashboard: {
			hide() {},
			set_headline() {},
		},
		is_new: () => false,
		is_dirty: () => false,
		set_query() {},
		set_df_property() {},
		add_custom_button(label, fn, group) {
			buttons.push({ label, fn, group });
		},
	};
	return { frm, section, buttons };
}

test("BOQ Item renders Effective Planning Quantity beside Plan Variance for D-1 (100 / 0) and D (180 / +80)", () => {
	const calls = [];
	const { handlers } = loadBoqItemHandlers((opts) => {
		calls.push(opts);
	});

	// Day D-1: Effective Planning Quantity = 100, Plan Variance = 0 (Balanced)
	const dMinus1 = makeMockFrm({
		target_qty: 100,
		variance: 0,
		status: "Balanced",
		last_scope_revision: null,
		header_status: "Locked",
		stage_plan_revisions_enabled: true,
	});
	handlers["BOQ Item"].refresh(dMinus1.frm);

	const panel1 = dMinus1.section.querySelector(".ct-stage-plan-summary");
	assert.ok(panel1, "Stage planning summary panel must be mounted on D-1");
	assert.equal(panel1.getAttribute("role"), "status");
	assert.match(
		panel1.querySelector('[data-ct-metric="effective_planning_qty"]').textContent,
		/Effective Planning Quantity:\s*100 m3/
	);
	assert.match(
		panel1.querySelector('[data-ct-metric="plan_variance"]').textContent,
		/Plan Variance:\s*0 m3/
	);
	assert.match(panel1.querySelector('[data-ct-metric="plan_variance"]').textContent, /Balanced/);
	assert.ok(
		panel1.querySelector(".ct-reconcile-stage-plan-btn"),
		"Inline Reconcile Stage Plan button must render"
	);
	assert.ok(
		dMinus1.buttons.some((b) => b.label === "Reconcile Stage Plan" && b.group === "Stages"),
		"Stages -> Reconcile Stage Plan button must be added"
	);

	// Day D: Effective Planning Quantity = 180, Plan Variance = +80 (Unallocated Surplus)
	const dayD = makeMockFrm({
		target_qty: 180,
		variance: 80,
		status: "Unallocated Surplus",
		last_scope_revision: "REV-DWG-180",
		header_status: "Locked",
		stage_plan_revisions_enabled: true,
	});
	handlers["BOQ Item"].refresh(dayD.frm);

	const panelD = dayD.section.querySelector(".ct-stage-plan-summary");
	assert.ok(panelD, "Stage planning summary panel must be mounted on D");
	assert.match(
		panelD.querySelector('[data-ct-metric="effective_planning_qty"]').textContent,
		/Effective Planning Quantity:\s*180 m3/
	);
	assert.match(
		panelD.querySelector('[data-ct-metric="plan_variance"]').textContent,
		/Plan Variance:\s*\+80 m3/
	);
	assert.match(
		panelD.querySelector('[data-ct-metric="plan_variance"]').textContent,
		/Unallocated Surplus/
	);
	assert.match(
		panelD.querySelector('[data-ct-metric="scope_revision"]').textContent,
		/REV-DWG-180/
	);

	// Clicking inline Reconcile Stage Plan invokes prepare_stage_plan_revision API
	panelD.querySelector(".ct-reconcile-stage-plan-btn").click();
	assert.ok(
		calls.some(
			(c) =>
				c.method === "construction.api.stage_plan_revision_api.prepare_stage_plan_revision"
		),
		"Clicking Reconcile Stage Plan must invoke prepare_stage_plan_revision"
	);
});
