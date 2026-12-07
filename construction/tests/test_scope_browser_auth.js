"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { PassThrough } = require("node:stream");
const { spawnSync } = require("node:child_process");

const SCOPE_BROWSER_PATH = path.resolve(__dirname, "test_browser_scope.js");
const scopeBrowser = require("./test_browser_scope.js");

function makeMockBrowserRuntime({
	csrfToken = "desk-csrf-token-123",
	scripts = ["/assets/construction/js/scope_context_report_filters.js"],
	shellOnlyReport = null,
	delayedErrorReport = null,
	closeError = null,
	missingScript = false,
} = {}) {
	const events = [];
	const browserClosed = { count: 0 };

	const loadChromiumImpl = () => ({
		async launch() {
			return {
				async newContext() {
					return {
						async addCookies(cookies) {
							events.push({ type: "cookies", cookies });
						},
						async newPage() {
							const handlers = { pageerror: [], console: [] };
							let currentUrl = "";
							return {
								on(name, fn) {
									if (handlers[name]) handlers[name].push(fn);
								},
								async goto(url) {
									currentUrl = url;
									events.push({ type: "goto", url });
									return { status: () => 200 };
								},
								async evaluate(fn) {
									const prevWindow = globalThis.window;
									globalThis.window = {
										frappe: csrfToken ? { csrf_token: csrfToken } : {},
									};
									try {
										return fn();
									} finally {
										globalThis.window = prevWindow;
									}
								},
								async $$eval(_sel, _fn) {
									return missingScript
										? ["/assets/frappe/js/desk.min.js"]
										: scripts;
								},
								async waitForFunction(predicate, arg, opts) {
									events.push({
										type: "waitForFunction",
										arg,
										timeout: opts ? opts.timeout : undefined,
									});
									const reportName = decodeURIComponent(
										currentUrl.split("/app/query-report/")[1] || ""
									);
									if (shellOnlyReport && reportName === shellOnlyReport) {
										const prevWindow = globalThis.window;
										globalThis.window = { frappe: { query_report: null } };
										try {
											assert.equal(predicate(arg), false);
										} finally {
											globalThis.window = prevWindow;
										}
										throw new Error("Waiting failed: 30000ms exceeded");
									}
									return true;
								},
								async waitForTimeout(ms) {
									events.push({ type: "waitForTimeout", ms, currentUrl });
									const reportName = decodeURIComponent(
										currentUrl.split("/app/query-report/")[1] || ""
									);
									if (delayedErrorReport && reportName === delayedErrorReport) {
										for (const fn of handlers.console) {
											fn({
												type: () => "error",
												text: () =>
													"scope_context_report_filters delayed init TypeError",
											});
										}
									}
								},
							};
						},
					};
				},
				async close() {
					browserClosed.count++;
					if (closeError) {
						throw closeError;
					}
				},
			};
		},
	});

	return { loadChromiumImpl, events, browserClosed };
}

function makeMockFetch({ logoutStatus = 200, expectedCsrf = "desk-csrf-token-123" } = {}) {
	const fetchCalls = [];
	const fetchImpl = async (url, init) => {
		fetchCalls.push({ url, init });
		if (url.endsWith("/api/method/login")) {
			return {
				ok: true,
				status: 200,
				headers: { getSetCookie: () => ["sid=auth-sid-1; Path=/"] },
			};
		}
		if (url.endsWith("/api/method/logout")) {
			if (expectedCsrf && init.headers["X-Frappe-CSRF-Token"] !== expectedCsrf) {
				return { ok: false, status: 403, headers: { getSetCookie: () => [] } };
			}
			return {
				ok: logoutStatus >= 200 && logoutStatus < 300,
				status: logoutStatus,
				headers: { getSetCookie: () => [] },
			};
		}
		throw new Error(`Unexpected fetch URL: ${url}`);
	};
	return { fetchImpl, fetchCalls };
}

function makeStdinWithPassword(pw = "valid-secret&1=2") {
	const stdin = new PassThrough();
	stdin.isTTY = false;
	stdin.end(pw + "\n");
	return stdin;
}

test("test_browser_scope.js contains no hardcoded Administrator password", () => {
	const src = fs.readFileSync(SCOPE_BROWSER_PATH, "utf8");
	assert.equal(src.includes("test123"), false);
	assert.equal(scopeBrowser.REPORTS.length, 11);
});

test("parseArgs rejects argv secrets and unknown flags without reflecting values", () => {
	assert.deepEqual(scopeBrowser.parseArgs([], {}), {
		baseUrl: "http://v16.localhost:8000",
		user: "Administrator",
		passwordFile: null,
	});

	assert.deepEqual(
		scopeBrowser.parseArgs(
			[
				"--base-url=http://127.0.0.1:8001/",
				"--user",
				"finance@example.com",
				"--password-file=/tmp/pw.txt",
			],
			{}
		),
		{
			baseUrl: "http://127.0.0.1:8001",
			user: "finance@example.com",
			passwordFile: "/tmp/pw.txt",
		}
	);

	for (const badArg of [
		["--password", "SYNTHETIC_SECRET_1"],
		["--password=SYNTHETIC_SECRET_2"],
		["--pwd", "SYNTHETIC_SECRET_3"],
		["--pwd=SYNTHETIC_SECRET_4"],
		["-p", "SYNTHETIC_SECRET_5"],
		["-p=SYNTHETIC_SECRET_6"],
	]) {
		assert.throws(
			() => scopeBrowser.parseArgs(badArg, {}),
			/Refusing password on command-line argv/
		);
	}

	assert.throws(
		() => scopeBrowser.parseArgs(["--passwrod=SYNTHETIC_SECRET_TYPO"], {}),
		(err) => {
			assert.match(err.message, /Unsupported CLI argument/);
			assert.equal(err.message.includes("SYNTHETIC_SECRET_TYPO"), false);
			assert.equal(err.message.includes("passwrod"), false);
			return true;
		}
	);
});

test("subprocess with mistyped password option never leaks secret in stdout or stderr", () => {
	for (const args of [
		["--passwrod=SYNTHETIC_LEAK_991"],
		["--password=SYNTHETIC_LEAK_992"],
		["SYNTHETIC_LEAK_993"],
	]) {
		const res = spawnSync(process.execPath, [SCOPE_BROWSER_PATH, ...args], {
			input: "",
			encoding: "utf8",
			timeout: 15000,
		});
		assert.equal(res.status, 2);
		for (const needle of ["SYNTHETIC_LEAK_991", "SYNTHETIC_LEAK_992", "SYNTHETIC_LEAK_993"]) {
			assert.equal(res.stdout.includes(needle), false);
			assert.equal(res.stderr.includes(needle), false);
		}
	}
});

test("resolvePassword reads special characters from non-TTY stdin and fails closed when empty", async () => {
	const streamOk = new PassThrough();
	streamOk.isTTY = false;
	const pwPromise = scopeBrowser.resolvePassword({ input: streamOk });
	streamOk.end("p@ss&word+1=2\r\n");
	assert.equal(await pwPromise, "p@ss&word+1=2");

	const streamEmpty = new PassThrough();
	streamEmpty.isTTY = false;
	const emptyPromise = scopeBrowser.resolvePassword({ input: streamEmpty });
	streamEmpty.end("\n");
	await assert.rejects(emptyPromise, /Empty non-TTY password input/);
});

test("resolvePassword reads hidden TTY prompt without echoing", async () => {
	const ttyIn = new PassThrough();
	ttyIn.isTTY = true;
	ttyIn.isRaw = false;
	const rawModeStates = [];
	ttyIn.setRawMode = (mode) => {
		ttyIn.isRaw = mode;
		rawModeStates.push(mode);
	};
	let stderrOut = "";
	const ttyOut = {
		write(chunk) {
			stderrOut += chunk;
		},
	};

	const pwPromise = scopeBrowser.resolvePassword({
		input: ttyIn,
		output: ttyOut,
		user: "Administrator",
		baseUrl: "http://v16.localhost:8000",
	});
	ttyIn.write("ab");
	ttyIn.write("\u007fc&+=\r");
	assert.equal(await pwPromise, "ac&+=");
	assert.equal(stderrOut, "Password for Administrator on http://v16.localhost:8000: \n");
	assert.deepEqual(rawModeStates, [true, false]);
});

test("resolvePassword reads --password-file first line and rejects empty file", async () => {
	const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "browser-scope-auth-"));
	try {
		const pwPath = path.join(tmpDir, "pw.txt");
		fs.writeFileSync(pwPath, "sec&ret+line=1\nignored-second-line\n", { mode: 0o600 });
		assert.equal(
			await scopeBrowser.resolvePassword({ passwordFile: pwPath }),
			"sec&ret+line=1"
		);

		const emptyPath = path.join(tmpDir, "empty.txt");
		fs.writeFileSync(emptyPath, "\n", { mode: 0o600 });
		await assert.rejects(
			scopeBrowser.resolvePassword({ passwordFile: emptyPath }),
			/Password file is empty/
		);
	} finally {
		fs.rmSync(tmpDir, { recursive: true, force: true });
	}
});

test("extractSidFromSetCookie and buildCookieForBaseUrl handle session headers safely", () => {
	assert.equal(
		scopeBrowser.extractSidFromSetCookie({
			getSetCookie: () => ["system_user=yes; Path=/", "sid=real-sid-123; Path=/; HttpOnly"],
		}),
		"real-sid-123"
	);
	assert.equal(
		scopeBrowser.extractSidFromSetCookie({
			getSetCookie: () => ["sid=Guest; Path=/", "sid=None; Path=/"],
		}),
		null
	);
	assert.equal(
		scopeBrowser.extractSidFromSetCookie({
			get: (n) =>
				n === "set-cookie"
					? "foo=bar; Expires=Mon, 07 Dec 2026 00:00:00 GMT, sid=abc-99; Path=/"
					: null,
		}),
		"abc-99"
	);

	assert.deepEqual(scopeBrowser.buildCookieForBaseUrl("http://v16.localhost:8000", "abc-99"), {
		name: "sid",
		value: "abc-99",
		domain: "v16.localhost",
		path: "/",
	});
});

test("getSid uses URL-encoded login body and logoutSid enforces CSRF token and non-2xx failure", async () => {
	const calls = [];
	const okFetch = async (url, init) => {
		calls.push({ url, init });
		if (url.endsWith("/api/method/login")) {
			return {
				ok: true,
				status: 200,
				headers: { getSetCookie: () => ["sid=session-xyz; Path=/"] },
			};
		}
		return { ok: true, status: 200, headers: { getSetCookie: () => [] } };
	};

	const sid = await scopeBrowser.getSid(
		"http://v16.localhost:8000",
		"Administrator",
		"a&b+c=d",
		okFetch
	);
	assert.equal(sid, "session-xyz");
	assert.equal(calls[0].init.body, "usr=Administrator&pwd=a%26b%2Bc%3Dd");

	await scopeBrowser.logoutSid("http://v16.localhost:8000", sid, {
		csrfToken: "csrf-abc",
		fetchImpl: okFetch,
	});
	assert.equal(calls[1].url, "http://v16.localhost:8000/api/method/logout");
	assert.equal(calls[1].init.headers.Cookie, "sid=session-xyz");
	assert.equal(calls[1].init.headers["X-Frappe-CSRF-Token"], "csrf-abc");

	await assert.rejects(
		scopeBrowser.logoutSid("http://v16.localhost:8000", sid, {
			csrfToken: null,
			fetchImpl: async () => ({ ok: false, status: 403 }),
		}),
		/Could not log out session \(HTTP 403\)/
	);
});

test("checkQueryReportReadyInPage distinguishes Desk shell/loading states from settled named reports", () => {
	const prevWindow = globalThis.window;
	try {
		// Shell only: no query_report
		globalThis.window = { frappe: {} };
		assert.equal(scopeBrowser.checkQueryReportReadyInPage("General Ledger"), false);

		// Wrong report_name
		globalThis.window = {
			frappe: {
				get_route: () => ["query-report", "Trial Balance"],
				query_report: {
					report_name: "Trial Balance",
					report_doc: { name: "Trial Balance" },
					report_settings: {},
					filters: [],
					refreshed_at: "2026-12-07 17:00:00",
				},
			},
		};
		assert.equal(scopeBrowser.checkQueryReportReadyInPage("General Ledger"), false);

		// Failed run call: refresh()'s promise never settles, so loading stays visible
		globalThis.window = {
			frappe: {
				get_route: () => ["query-report", "General Ledger"],
				query_report: {
					report_name: "General Ledger",
					report_doc: { name: "General Ledger" },
					report_settings: {},
					filters: [],
					$loading: { is: () => true },
					$message: { is: () => true, text: () => "Loading..." },
					last_ajax: { readyState: 4 },
				},
			},
		};
		assert.equal(scopeBrowser.checkQueryReportReadyInPage("General Ledger"), false);

		// Executed report rendered into a datatable
		globalThis.window = {
			frappe: {
				get_route: () => ["query-report", "General Ledger"],
				query_report: {
					report_name: "General Ledger",
					report_doc: { name: "General Ledger" },
					report_settings: {},
					filters: [{ fieldname: "company" }],
					$loading: { is: () => false },
					last_ajax: { readyState: 4 },
					refreshed_at: "2026-12-07 17:00:00",
					datatable: {},
				},
			},
		};
		assert.equal(scopeBrowser.checkQueryReportReadyInPage("General Ledger"), true);

		// Executed report with no rows: refreshed_at + visible "nothing to show" message
		globalThis.window = {
			frappe: {
				get_route: () => ["query-report", "Cash Flow"],
				query_report: {
					report_name: "Cash Flow",
					report_doc: { name: "Cash Flow" },
					report_settings: {},
					filters: [],
					$loading: { is: () => false },
					last_ajax: { readyState: 4 },
					refreshed_at: "2026-12-07 17:00:00",
					$message: { is: () => true, text: () => "Nothing to show" },
				},
			},
		};
		assert.equal(scopeBrowser.checkQueryReportReadyInPage("Cash Flow"), true);

		// Missing mandatory filter: refresh() aborts before the run call with
		// "Please set filters" (loading hidden, message visible, no refreshed_at).
		globalThis.window = {
			frappe: {
				get_route: () => ["query-report", "Cash Flow"],
				query_report: {
					report_name: "Cash Flow",
					report_doc: { name: "Cash Flow" },
					report_settings: {},
					filters: [],
					$loading: { is: () => false },
					$message: { is: () => true, text: () => "Please set filters" },
				},
			},
		};
		assert.equal(scopeBrowser.checkQueryReportReadyInPage("Cash Flow"), false);

		// Run succeeded but rendering crashed: refreshed_at set, yet no datatable,
		// no visible report and no message -> not settled.
		globalThis.window = {
			frappe: {
				get_route: () => ["query-report", "Cash Flow"],
				query_report: {
					report_name: "Cash Flow",
					report_doc: { name: "Cash Flow" },
					report_settings: {},
					filters: [],
					$loading: { is: () => false },
					last_ajax: { readyState: 4 },
					refreshed_at: "2026-12-07 17:00:00",
					$report: { is: () => false },
					$message: { is: () => false, text: () => "" },
				},
			},
		};
		assert.equal(scopeBrowser.checkQueryReportReadyInPage("Cash Flow"), false);

		// render_datatable() shows $report before building the DataTable: a throw in
		// get_datatable_options()/new DataTable() leaves $report visible with datatable null.
		globalThis.window = {
			frappe: {
				get_route: () => ["query-report", "Cash Flow"],
				query_report: {
					report_name: "Cash Flow",
					report_doc: { name: "Cash Flow" },
					report_settings: {},
					filters: [],
					$loading: { is: () => false },
					last_ajax: { readyState: 4 },
					refreshed_at: "2026-12-07 17:00:00",
					$report: { is: () => true },
					datatable: null,
					$message: { is: () => false, text: () => "" },
				},
			},
		};
		assert.equal(scopeBrowser.checkQueryReportReadyInPage("Cash Flow"), false);
	} finally {
		globalThis.window = prevWindow;
	}
});

test("describeQueryReportStateInPage and verifyReportPage surface why a report never became ready", async () => {
	const prevWindow = globalThis.window;
	try {
		globalThis.window = { frappe: {} };
		assert.deepEqual(scopeBrowser.describeQueryReportStateInPage("General Ledger"), {
			query_report: false,
		});

		globalThis.window = {
			frappe: {
				query_report: {
					report_name: "Cash Flow",
					report_doc: { name: "Cash Flow" },
					$loading: { is: () => false },
					$message: { is: () => true, text: () => "Please set filters" },
				},
			},
		};
		const state = scopeBrowser.describeQueryReportStateInPage("Cash Flow");
		assert.equal(state.query_report, true);
		assert.equal(state.run_completed, false);
		assert.equal(state.message_visible, true);
		assert.equal(state.message_text, "Please set filters");
	} finally {
		globalThis.window = prevWindow;
	}

	const page = {
		waitForFunctionOpts: null,
		async goto() {
			return { status: () => 200 };
		},
		async waitForFunction(_fn, _arg, opts) {
			this.waitForFunctionOpts = opts;
			throw new Error("Waiting failed: 30000ms exceeded");
		},
		async evaluate(fn, arg) {
			const prev = globalThis.window;
			globalThis.window = {
				frappe: {
					query_report: {
						report_name: arg,
						report_doc: { name: arg },
						$loading: { is: () => false },
						$message: { is: () => true, text: () => "Please set filters" },
					},
				},
			};
			try {
				return fn(arg);
			} finally {
				globalThis.window = prev;
			}
		},
		async waitForTimeout() {},
	};

	const res = await scopeBrowser.verifyReportPage(
		page,
		"http://v16.localhost:8000",
		"Cash Flow",
		[],
		{
			settleMs: 0,
		}
	);
	assert.equal(res.status, 200);
	assert.equal(res.ready, false);
	assert.equal(res.ok, false);
	assert.match(res.readyError, /did not initialize to ready state/);
	assert.match(res.readyError, /State: /);
	assert.match(res.readyError, /"run_completed":false/);
	assert.match(res.readyError, /Please set filters/);
	// Readiness waits for the run call to finish, so the default budget matches gotoTimeoutMs.
	assert.equal(page.waitForFunctionOpts.timeout, 30000);
});

test("run passes all 11 reports cleanly and sends Desk CSRF token on logout", async () => {
	const { loadChromiumImpl, browserClosed, events } = makeMockBrowserRuntime({
		csrfToken: "csrf-live-token-99",
	});
	const { fetchImpl, fetchCalls } = makeMockFetch({ expectedCsrf: "csrf-live-token-99" });

	const res = await scopeBrowser.run({
		argv: [],
		env: {},
		input: makeStdinWithPassword(),
		fetchImpl,
		loadChromiumImpl,
		settleMs: 0,
		log: () => {},
		errorLog: () => {},
	});

	assert.equal(res.exitCode, 0);
	assert.equal(res.failed, 0);
	assert.equal(res.reportResults.length, 11);
	assert.equal(res.cleanupErrors.length, 0);
	assert.equal(browserClosed.count, 1);

	// run() forwards its own readiness budget; readiness now waits for the run call.
	const waitCalls = events.filter((e) => e.type === "waitForFunction");
	assert.equal(waitCalls.length, 11);
	for (const call of waitCalls) {
		assert.equal(call.timeout, 30000);
	}

	const logoutCall = fetchCalls.find((c) => c.url.endsWith("/api/method/logout"));
	assert.ok(logoutCall);
	assert.equal(logoutCall.init.headers.Cookie, "sid=auth-sid-1");
	assert.equal(logoutCall.init.headers["X-Frappe-CSRF-Token"], "csrf-live-token-99");
});

test("run fails on shell-only HTTP 200 report and captures delayed errors inside settle window", async () => {
	const shellRun = makeMockBrowserRuntime({ shellOnlyReport: "Trial Balance" });
	const shellFetch = makeMockFetch();
	const shellLogs = [];
	const shellRes = await scopeBrowser.run({
		argv: [],
		env: {},
		input: makeStdinWithPassword(),
		fetchImpl: shellFetch.fetchImpl,
		loadChromiumImpl: shellRun.loadChromiumImpl,
		settleMs: 0,
		log: (...args) => shellLogs.push(args.join(" ")),
		errorLog: () => {},
	});
	assert.equal(shellRes.exitCode, 1);
	assert.equal(shellRes.failed, 1);
	const tbRes = shellRes.reportResults.find((r) => r.report === "Trial Balance");
	assert.equal(tbRes.status, 200);
	assert.equal(tbRes.ready, false);
	assert.equal(tbRes.ok, false);
	assert.match(tbRes.readyError, /did not initialize to ready state/);
	assert.match(tbRes.readyError, /State: /);

	const delayedRun = makeMockBrowserRuntime({ delayedErrorReport: "Cash Flow" });
	const delayedFetch = makeMockFetch();
	const delayedRes = await scopeBrowser.run({
		argv: [],
		env: {},
		input: makeStdinWithPassword(),
		fetchImpl: delayedFetch.fetchImpl,
		loadChromiumImpl: delayedRun.loadChromiumImpl,
		settleMs: 800,
		log: () => {},
		errorLog: () => {},
	});
	assert.equal(delayedRes.exitCode, 1);
	assert.equal(delayedRes.failed, 1);
	const cfRes = delayedRes.reportResults.find((r) => r.report === "Cash Flow");
	assert.equal(cfRes.status, 200);
	assert.equal(cfRes.ready, true);
	assert.equal(cfRes.ok, false);
	assert.equal(cfRes.consoleErrors.length, 1);
	assert.match(cfRes.consoleErrors[0], /scope_context_report_filters delayed init/);
});

test("logout runs even if browser.close throws, and cleanup errors fail visibly without masking report/primary errors", async () => {
	// 1. browser.close() throws, logout succeeds -> fail-visible cleanup error, logout still executed
	const closeErrRuntime = makeMockBrowserRuntime({
		closeError: new Error("browser crash on close"),
	});
	const closeErrFetch = makeMockFetch();
	const closeErrLogs = [];
	const closeRes = await scopeBrowser.run({
		argv: [],
		env: {},
		input: makeStdinWithPassword(),
		fetchImpl: closeErrFetch.fetchImpl,
		loadChromiumImpl: closeErrRuntime.loadChromiumImpl,
		settleMs: 0,
		log: () => {},
		errorLog: (...args) => closeErrLogs.push(args.join(" ")),
	});
	assert.equal(closeRes.exitCode, 1);
	assert.equal(closeRes.cleanupErrors.length, 1);
	assert.ok(closeErrFetch.fetchCalls.some((c) => c.url.endsWith("/api/method/logout")));
	assert.match(closeErrLogs.join("\n"), /browser crash on close/);

	// 2. Shell report fails AND logout fails 403 -> both surfaced cleanly
	const bothRuntime = makeMockBrowserRuntime({ shellOnlyReport: "General Ledger" });
	const bothFetch = makeMockFetch({ logoutStatus: 403 });
	const bothErrLogs = [];
	const bothRes = await scopeBrowser.run({
		argv: [],
		env: {},
		input: makeStdinWithPassword(),
		fetchImpl: bothFetch.fetchImpl,
		loadChromiumImpl: bothRuntime.loadChromiumImpl,
		settleMs: 0,
		log: () => {},
		errorLog: (...args) => bothErrLogs.push(args.join(" ")),
	});
	assert.equal(bothRes.exitCode, 1);
	assert.equal(bothRes.failed, 1);
	assert.equal(bothRes.cleanupErrors.length, 1);
	assert.match(bothErrLogs.join("\n"), /HTTP 403/);

	// 3. Primary error thrown AND logout fails -> primary error rethrown with cleanupErrors attached
	const crashRuntime = makeMockBrowserRuntime({ missingScript: true });
	const crashFetch = makeMockFetch({ logoutStatus: 500 });
	await assert.rejects(
		scopeBrowser.run({
			argv: [],
			env: {},
			input: makeStdinWithPassword(),
			fetchImpl: crashFetch.fetchImpl,
			loadChromiumImpl: crashRuntime.loadChromiumImpl,
			settleMs: 0,
			log: () => {},
			errorLog: () => {},
		}),
		(err) => {
			assert.match(err.message, /scope_context_report_filters\.js is not loaded/);
			assert.equal(Array.isArray(err.cleanupErrors), true);
			assert.equal(err.cleanupErrors.length, 1);
			return true;
		}
	);
});
