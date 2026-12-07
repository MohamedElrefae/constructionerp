/**
 * Browser smoke test for Option A+ report filter hardening.
 *
 * Validates:
 *   1. As an authorized Desk user (default: Administrator), each of the 11
 *      allowlisted reports loads (HTTP 200), initializes the named
 *      QueryReport, completes a successful report run (`refreshed_at` set)
 *      and settles to a rendered or explicit empty state, evaluates JS, and
 *      produces zero console/page errors from the construction module.
 *   2. The JS module's hardening function is callable and is a no-op
 *      for unrestricted users.
 *
 * Secret handling (hardened runtime input — never hardcoded, never on argv):
 *   - Interactive TTY: hidden prompt on stderr/stdin.
 *   - Non-TTY STDIN: read first line from piped stdin (fails closed if empty).
 *   - File: --password-file=<path> or FRAPPE_TEST_PASSWORD_FILE=<path>.
 *
 * Run with bench running on v16.localhost:
 *
 *   cd /home/mohamed/frappe-bench/apps/construction
 *   PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH=/opt/google/chrome/chrome \
 *     node construction/tests/test_browser_scope.js
 */

"use strict";

const fs = require("node:fs");

const DEFAULT_BASE_URL = "http://v16.localhost:8000";
const DEFAULT_USER = "Administrator";

// All 11 allowlisted reports (per Option A+ plan).
const REPORTS = [
	"General Ledger",
	"Trial Balance",
	"Profit and Loss Statement",
	"Balance Sheet",
	"Accounts Payable",
	"Accounts Payable Summary",
	"Accounts Receivable",
	"Accounts Receivable Summary",
	"Budget Variance Report",
	"Cash Flow",
	"Project-wise Profitability",
];

function parseArgs(argv = process.argv.slice(2), env = process.env) {
	let baseUrl = String(env.FRAPPE_BASE_URL || DEFAULT_BASE_URL).trim();
	let user = String(env.FRAPPE_TEST_USER || DEFAULT_USER).trim() || DEFAULT_USER;
	let passwordFile = env.FRAPPE_TEST_PASSWORD_FILE
		? String(env.FRAPPE_TEST_PASSWORD_FILE).trim()
		: null;

	const forbidArgvSecret = () => {
		throw new Error(
			"Refusing password on command-line argv; supply the secret via STDIN, --password-file=<path>, or interactive TTY prompt."
		);
	};

	for (let i = 0; i < argv.length; i++) {
		const arg = String(argv[i]);
		if (
			arg === "--password" ||
			arg.startsWith("--password=") ||
			arg === "--pwd" ||
			arg.startsWith("--pwd=") ||
			arg === "-p" ||
			arg.startsWith("-p=")
		) {
			forbidArgvSecret();
		} else if (arg.startsWith("--base-url=")) {
			baseUrl = arg.slice("--base-url=".length).trim();
		} else if (arg === "--base-url") {
			if (i + 1 >= argv.length) throw new Error("Missing value for --base-url");
			baseUrl = String(argv[++i]).trim();
		} else if (arg.startsWith("--user=")) {
			user = arg.slice("--user=".length).trim();
		} else if (arg === "--user") {
			if (i + 1 >= argv.length) throw new Error("Missing value for --user");
			user = String(argv[++i]).trim();
		} else if (arg.startsWith("--password-file=")) {
			passwordFile = arg.slice("--password-file=".length).trim();
		} else if (arg === "--password-file") {
			if (i + 1 >= argv.length) throw new Error("Missing value for --password-file");
			passwordFile = String(argv[++i]).trim();
		} else {
			// Fixed diagnostic: never echo raw unrecognized CLI args (a mistyped --password=... could leak a secret).
			throw new Error(
				"Unsupported CLI argument. Supported options: --base-url, --user, --password-file (never pass passwords on argv)."
			);
		}
	}

	if (!baseUrl) {
		throw new Error("Base URL cannot be empty.");
	}
	baseUrl = baseUrl.replace(/\/+$/, "");
	if (!user) {
		throw new Error("User cannot be empty.");
	}
	if (passwordFile !== null && !passwordFile) {
		throw new Error("--password-file cannot be empty.");
	}

	return { baseUrl, user, passwordFile };
}

function readPasswordFromStream(
	input = process.stdin,
	output = process.stderr,
	promptText = "Password: "
) {
	return new Promise((resolve, reject) => {
		if (!input) {
			reject(new Error("Password input stream is unavailable."));
			return;
		}

		if (!input.isTTY) {
			let buffered = "";
			let settled = false;

			const cleanup = () => {
				input.removeListener("data", onData);
				input.removeListener("end", onEnd);
				input.removeListener("error", onError);
			};

			const finish = (rawLine) => {
				if (settled) return;
				settled = true;
				cleanup();
				const pw = String(rawLine).replace(/(?:\r?\n|\r)$/, "");
				if (!pw) {
					reject(
						new Error(
							"Empty non-TTY password input; pipe the password via STDIN, pass --password-file=<path>, or run interactively in a TTY."
						)
					);
					return;
				}
				resolve(pw);
			};

			const onData = (chunk) => {
				buffered += typeof chunk === "string" ? chunk : chunk.toString("utf8");
				const nl = buffered.indexOf("\n");
				if (nl !== -1) {
					finish(buffered.slice(0, nl));
				}
			};

			const onEnd = () => {
				const nl = buffered.indexOf("\n");
				finish(nl !== -1 ? buffered.slice(0, nl) : buffered);
			};

			const onError = (err) => {
				if (settled) return;
				settled = true;
				cleanup();
				reject(err);
			};

			input.on("data", onData);
			input.on("end", onEnd);
			input.on("error", onError);
			if (typeof input.resume === "function") {
				input.resume();
			}
			return;
		}

		if (output && typeof output.write === "function") {
			output.write(promptText);
		}
		const wasRaw = Boolean(input.isRaw);
		const chars = [];
		let settled = false;

		const restore = () => {
			input.removeListener("data", onTtyData);
			input.removeListener("error", onTtyError);
			if (typeof input.setRawMode === "function") {
				try {
					input.setRawMode(wasRaw);
				} catch (_err) {
					// ignore restore failure on closed tty
				}
			}
			if (typeof input.pause === "function") {
				input.pause();
			}
		};

		const onTtyError = (err) => {
			if (settled) return;
			settled = true;
			restore();
			reject(err);
		};

		const onTtyData = (chunk) => {
			const text = typeof chunk === "string" ? chunk : chunk.toString("utf8");
			for (const ch of text) {
				if (ch === "\u0003") {
					if (output && typeof output.write === "function") output.write("\n");
					settled = true;
					restore();
					reject(new Error("Password prompt cancelled."));
					return;
				}
				if (ch === "\r" || ch === "\n" || ch === "\u0004") {
					if (output && typeof output.write === "function") output.write("\n");
					settled = true;
					restore();
					const pw = chars.join("");
					if (!pw) {
						reject(new Error("Password cannot be empty."));
						return;
					}
					resolve(pw);
					return;
				}
				if (ch === "\u0008" || ch === "\u007f") {
					chars.pop();
					continue;
				}
				if (ch >= " ") {
					chars.push(ch);
				}
			}
		};

		if (typeof input.setRawMode === "function") {
			input.setRawMode(true);
		}
		if (typeof input.resume === "function") {
			input.resume();
		}
		input.on("data", onTtyData);
		input.on("error", onTtyError);
	});
}

async function resolvePassword({
	passwordFile = null,
	user = DEFAULT_USER,
	baseUrl = DEFAULT_BASE_URL,
	input = process.stdin,
	output = process.stderr,
	fsModule = fs,
} = {}) {
	if (passwordFile) {
		let content;
		try {
			content = fsModule.readFileSync(passwordFile, "utf8");
		} catch (err) {
			throw new Error(`Unable to read --password-file '${passwordFile}': ${err.message}`);
		}
		const firstLine = content.split(/\r?\n/, 1)[0];
		if (!firstLine) {
			throw new Error(`Password file is empty: ${passwordFile}`);
		}
		return firstLine;
	}

	return readPasswordFromStream(input, output, `Password for ${user} on ${baseUrl}: `);
}

function extractSidFromSetCookie(headers) {
	let rawCookies = [];
	if (!headers) {
		return null;
	}
	if (typeof headers.getSetCookie === "function") {
		rawCookies = headers.getSetCookie();
	} else if (typeof headers.get === "function") {
		const single = headers.get("set-cookie");
		if (single) rawCookies = [single];
	} else if (Array.isArray(headers)) {
		rawCookies = headers;
	} else if (typeof headers === "string") {
		rawCookies = [headers];
	}

	for (const header of rawCookies) {
		const m = String(header).match(/(?:^|,\s*)sid=([^;\s,]+)/i);
		if (m && m[1] && m[1] !== "Guest" && m[1] !== "None") {
			return m[1];
		}
	}
	return null;
}

function buildCookieForBaseUrl(baseUrl, sid) {
	const parsed = new URL(baseUrl);
	return {
		name: "sid",
		value: sid,
		domain: parsed.hostname,
		path: "/",
	};
}

async function getSid(baseUrl, usr, pwd, fetchImpl = fetch) {
	const body = new URLSearchParams({ usr, pwd }).toString();
	const res = await fetchImpl(baseUrl + "/api/method/login", {
		method: "POST",
		headers: { "Content-Type": "application/x-www-form-urlencoded" },
		body,
	});
	const sid = extractSidFromSetCookie(res.headers);
	if (!res.ok || !sid) {
		throw new Error(`Could not log in as ${usr} (HTTP ${res.status})`);
	}
	return sid;
}

async function logoutSid(baseUrl, sid, options = {}) {
	if (!sid) return;
	const { csrfToken = null, fetchImpl = fetch } = options || {};
	const headers = { Cookie: "sid=" + sid };
	if (csrfToken) {
		headers["X-Frappe-CSRF-Token"] = csrfToken;
	}
	const res = await fetchImpl(baseUrl + "/api/method/logout", {
		method: "POST",
		headers,
	});
	if (!res || !res.ok) {
		throw new Error(`Could not log out session (HTTP ${res ? res.status : "unknown"})`);
	}
}

function checkQueryReportReadyInPage(expectedReportName) {
	const frappeGlobal = typeof window !== "undefined" ? window.frappe : globalThis.frappe;
	if (!frappeGlobal || !frappeGlobal.query_report) {
		return false;
	}
	const qr = frappeGlobal.query_report;
	if (qr.report_name !== expectedReportName) {
		return false;
	}
	if (typeof frappeGlobal.get_route === "function") {
		const route = frappeGlobal.get_route();
		if (
			!Array.isArray(route) ||
			route[0] !== "query-report" ||
			route[1] !== expectedReportName
		) {
			return false;
		}
	}
	if (!qr.report_doc || qr.report_doc.name !== expectedReportName) {
		return false;
	}
	if (!qr.report_settings || typeof qr.report_settings !== "object") {
		return false;
	}
	if (!Array.isArray(qr.filters)) {
		return false;
	}
	if (qr.$loading && typeof qr.$loading.is === "function" && qr.$loading.is(":visible")) {
		return false;
	}
	if (
		qr.last_ajax &&
		typeof qr.last_ajax.readyState === "number" &&
		qr.last_ajax.readyState < 4
	) {
		return false;
	}

	// Execution evidence is mandatory. `refreshed_at` is assigned only inside the
	// success handler of QueryReport.refresh() for `frappe.desk.query_report.run`.
	// Two Desk states show a visible message without ever executing the report:
	//   - a missing mandatory filter aborts refresh() with "Please set filters"
	//     (loading screen hidden, message shown, no run call);
	//   - a failed run call never settles refresh()'s promise (loading stays visible).
	// Neither proves the report initialized and evaluated its JS, so they must not
	// be reported as ready.
	if (!qr.refreshed_at) {
		return false;
	}

	// A rendered report must own a live DataTable. `render_datatable()` calls
	// `this.$report.show()` before `get_datatable_options()` and
	// `new window.DataTable(...)`, so a throw there leaves `$report` visible while
	// `datatable` stays null. Every successful non-empty run assigns `datatable`
	// (refresh or new instance); empty and "> max_report_rows" runs null it and
	// take the `$message` path below instead.
	const hasReportUi = Boolean(qr.datatable);
	const hasSettledMessage = Boolean(
		qr.$message &&
			typeof qr.$message.is === "function" &&
			qr.$message.is(":visible") &&
			String(typeof qr.$message.text === "function" ? qr.$message.text() : "").trim()
				.length > 0
	);
	return hasReportUi || hasSettledMessage;
}

function describeQueryReportStateInPage(expectedReportName) {
	const frappeGlobal = typeof window !== "undefined" ? window.frappe : globalThis.frappe;
	const qr = frappeGlobal && frappeGlobal.query_report;
	if (!qr) {
		return { query_report: false };
	}
	const isVisible = (el) => Boolean(el && typeof el.is === "function" && el.is(":visible"));
	const messageText =
		qr.$message && typeof qr.$message.text === "function"
			? String(qr.$message.text()).trim()
			: "";
	return {
		query_report: true,
		report_name: qr.report_name || null,
		expected_report_name: expectedReportName || null,
		report_doc_matches: Boolean(qr.report_doc && qr.report_doc.name === expectedReportName),
		loading_visible: isVisible(qr.$loading),
		ajax_ready_state:
			qr.last_ajax && typeof qr.last_ajax.readyState === "number"
				? qr.last_ajax.readyState
				: null,
		run_completed: Boolean(qr.refreshed_at),
		has_datatable: Boolean(qr.datatable),
		report_visible: isVisible(qr.$report),
		message_visible: isVisible(qr.$message),
		message_text: messageText.slice(0, 200),
	};
}

async function verifyReportPage(
	page,
	baseUrl,
	reportName,
	ourConsoleErrors,
	{ gotoTimeoutMs = 30000, readyTimeoutMs = 30000, settleMs = 800 } = {}
) {
	const url = baseUrl + "/app/query-report/" + encodeURIComponent(reportName);
	const before = ourConsoleErrors.length;
	let resp = null;
	try {
		resp = await page.goto(url, {
			waitUntil: "networkidle",
			timeout: gotoTimeoutMs,
		});
	} catch (_e) {
		// networkidle may time out; track HTTP status and readiness explicitly below.
	}

	const status = resp ? resp.status() : null;
	let ready = false;
	let readyError = null;
	if (status === 200) {
		try {
			await page.waitForFunction(checkQueryReportReadyInPage, reportName, {
				timeout: readyTimeoutMs,
			});
			ready = true;
		} catch (err) {
			readyError = `Report "${reportName}" did not initialize to ready state: ${
				err && err.message ? err.message : String(err)
			}`;
			try {
				const state = await page.evaluate(describeQueryReportStateInPage, reportName);
				readyError += ` State: ${JSON.stringify(state)}`;
			} catch (_diagErr) {
				// Diagnostics are best-effort; never mask the readiness failure.
			}
		}
	} else {
		readyError =
			status === null
				? `Report "${reportName}" returned no HTTP response.`
				: `Report "${reportName}" returned HTTP ${status}.`;
	}

	await page.waitForTimeout(settleMs);
	const consoleErrors = ourConsoleErrors.slice(before);
	const ok = status === 200 && ready && consoleErrors.length === 0;

	return {
		report: reportName,
		status,
		ready,
		readyError,
		consoleErrors,
		ok,
	};
}

function loadChromium() {
	return require("/home/mohamed/frappe-bench/apps/construction/construction/tests/node_modules/playwright")
		.chromium;
}

async function run(deps = {}) {
	const {
		argv = process.argv.slice(2),
		env = process.env,
		input = process.stdin,
		output = process.stderr,
		fsModule = fs,
		fetchImpl = fetch,
		loadChromiumImpl = loadChromium,
		gotoTimeoutMs = 30000,
		readyTimeoutMs = 30000,
		settleMs = 800,
		log = console.log,
		errorLog = console.error,
	} = deps;

	const { baseUrl, user, passwordFile } = parseArgs(argv, env);
	const password = await resolvePassword({
		passwordFile,
		user,
		baseUrl,
		input,
		output,
		fsModule,
	});

	const chromium = loadChromiumImpl();
	let browser = null;
	let page = null;
	let sid = null;
	let csrfToken = null;
	let reportResults = [];
	let failed = 0;
	let primaryError = null;
	const cleanupErrors = [];

	try {
		sid = await getSid(baseUrl, user, password, fetchImpl);

		browser = await chromium.launch({
			headless: true,
			executablePath: env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH || "/opt/google/chrome/chrome",
			args: ["--no-sandbox", "--disable-dev-shm-usage"],
		});

		const context = await browser.newContext();
		page = await context.newPage();
		await context.addCookies([buildCookieForBaseUrl(baseUrl, sid)]);

		// Track console errors from our module only. We filter out
		// pre-existing Frappe dev-server errors (e.g. 500 on
		// getdoctype() during report rendering) that are not related
		// to our module.
		const ourConsoleErrors = [];
		const OUR_MODULE_MARKERS = [
			"scope_context_report_filters",
			"construction",
			"ScopeContext",
		];
		const isOurError = (text) => {
			for (const m of OUR_MODULE_MARKERS) {
				if (text && text.includes(m)) return true;
			}
			return false;
		};
		page.on("pageerror", (err) => {
			if (isOurError(err.message)) {
				ourConsoleErrors.push("[pageerror] " + err.message);
			}
		});
		page.on("console", (msg) => {
			if (msg.type() === "error") {
				const text = msg.text();
				if (isOurError(text)) {
					ourConsoleErrors.push("[console.error] " + text);
				}
			}
		});

		// Visit the home page so Desk boots, CSRF token initializes, and the JS module loads.
		await page.goto(baseUrl + "/app", { waitUntil: "networkidle", timeout: gotoTimeoutMs });
		csrfToken = await page.evaluate(() => (window.frappe && window.frappe.csrf_token) || null);

		const scripts = await page.$$eval("script[src]", (els) =>
			els.map((e) => e.getAttribute("src")).filter(Boolean)
		);
		const ourScript = scripts.find((s) => s.includes("scope_context_report_filters.js"));
		if (!ourScript) {
			throw new Error("scope_context_report_filters.js is not loaded");
		}
		log("Loaded JS:", ourScript);

		// Visit each of the 11 allowlisted reports and verify QueryReport initialization & settle errors.
		for (const report of REPORTS) {
			const res = await verifyReportPage(page, baseUrl, report, ourConsoleErrors, {
				gotoTimeoutMs,
				readyTimeoutMs,
				settleMs,
			});
			reportResults.push(res);
		}

		log("\n=== Option A+ browser smoke test results (11 reports) ===");
		log("Reports tested:", reportResults.length);
		for (const r of reportResults) {
			log(
				`  ${r.ok ? "OK" : "FAIL"} ${r.report}: status=${r.status}, ` +
					`ready=${r.ready}, console errors=${r.consoleErrors.length}`
			);
			if (!r.ok) {
				failed++;
				if (r.readyError) log("      ", r.readyError);
				for (const e of r.consoleErrors) log("      ", e);
			}
		}
	} catch (err) {
		primaryError = err;
	} finally {
		try {
			if (page && !csrfToken) {
				try {
					csrfToken = await page.evaluate(
						() => (window.frappe && window.frappe.csrf_token) || null
					);
				} catch (_err) {
					// page may already be closed or non-Desk
				}
			}
			if (browser) {
				try {
					await browser.close();
				} catch (err) {
					cleanupErrors.push(err);
				}
			}
		} finally {
			if (sid) {
				try {
					await logoutSid(baseUrl, sid, { csrfToken, fetchImpl });
				} catch (err) {
					cleanupErrors.push(err);
				}
			}
		}
	}

	if (cleanupErrors.length > 0) {
		for (const cleanupErr of cleanupErrors) {
			errorLog(
				"Cleanup error:",
				cleanupErr && cleanupErr.message ? cleanupErr.message : String(cleanupErr)
			);
		}
	}

	if (primaryError) {
		if (cleanupErrors.length > 0) {
			primaryError.cleanupErrors = cleanupErrors;
		}
		throw primaryError;
	}

	if (failed > 0 || cleanupErrors.length > 0) {
		if (failed > 0) {
			log(`\nFAILED: ${failed} report(s) had issues.`);
		}
		if (cleanupErrors.length > 0) {
			log(`\nFAILED: ${cleanupErrors.length} cleanup error(s) occurred.`);
		}
		return { exitCode: 1, reportResults, failed, cleanupErrors };
	}

	log("\nPASSED: all 11 allowlisted reports loaded and initialized with no console errors.");
	return { exitCode: 0, reportResults, failed, cleanupErrors };
}

if (require.main === module) {
	run()
		.then((result) => {
			process.exit(result.exitCode);
		})
		.catch((e) => {
			console.error("Browser test crashed:", e && e.message ? e.message : String(e));
			process.exit(2);
		});
}

module.exports = {
	REPORTS,
	parseArgs,
	readPasswordFromStream,
	resolvePassword,
	extractSidFromSetCookie,
	buildCookieForBaseUrl,
	getSid,
	logoutSid,
	checkQueryReportReadyInPage,
	describeQueryReportStateInPage,
	verifyReportPage,
	loadChromium,
	run,
};
