# JS non-browser suite — skip analysis (PR #23 Step 5)

Environment: clean checkout of `9cb721acf1385030eb003f195c2eced1b07ca183`
(`/tmp/opencode/verify23-gates/apps/construction`), Node `v24.15.0`, non-root
uid `1000`, `F44_VENDOR_HERMETIC_CHILD` / `F44_PINNED_VENDOR_ROOT` /
`F44_PINNED_SCRIPT_MANAGER` / `CI` / `GITHUB_ACTIONS` unset unless stated.

## Observed counts

| Layout | Command | tests | pass | fail | skipped | Log |
|---|---|---:|---:|---:|---:|---|
| `apps/construction` with sibling `apps/frappe@314dec450f` + `apps/erpnext@316a03a7` | `node --test $(ls *.js \| grep -v '^test_browser_scope\.js$' \| grep -v '^test_print_settings_properties\.js$')` | 231 | 231 | 0 | 0 | `js-non-browser.log` |
| Isolated clone, no sibling vendor trees, `F44_PINNED_VENDOR_ROOT=/tmp/opencode/verify23-gates/apps` | same | 231 | 226 | 0 | 5 | `js-non-browser-isolated-with-vendor-root.log` |
| Isolated clone, no sibling vendor trees, no vendor env | same | 231 | 151 | 75 | 5 | `js-non-browser-isolated.log` (diagnostic only) |

The isolated run **with** `F44_PINNED_VENDOR_ROOT` reproduces the earlier
verifier-reported split exactly: **226 passed, 5 skipped, 0 failed**. The
`apps/` layout run reproduces the independent verifier's result: **231 passed,
0 skipped, 0 failed**.

## Every skip-capable test in the non-browser suite

A case-insensitive search of all 21 `construction/tests/test_*.js` files found
skip/todo/only constructs only in the two files below. The 19 non-browser files
in the gate command therefore have exactly these skip paths:

### 1. `test_timesheet_designation_client.js` — 5 vendor-dispatcher probe tests

These 5 tests all call `skipWithoutVendor(t)` when `createProbe({})` returns
`probe.vendorFile === null`. The skip reason emitted by Node is:

> `no qualified Frappe dispatcher is reachable in this environment to build the sibling vendor probe`

Condition (`qualifiedDispatcherSource()`):
- candidates are, in order:
  1. `process.env.F44_PINNED_SCRIPT_MANAGER` (if set),
  2. `<repo>/../frappe/frappe/public/js/frappe/form/script_manager.js`,
  3. `<repo>/../../frappe/frappe/public/js/frappe/form/script_manager.js`;
- a candidate is accepted only if its SHA-256 equals
  `e7204be9dc75381e7a979f7a46f4cc4b14cf0f7f27f18415b121ccc9e07ed025`
  (Frappe 16.65.0 / `314dec450f`);
- if no candidate matches, `probe.vendorFile` is `null` and these 5 tests skip.

Note: this file does **not** consult `F44_PINNED_VENDOR_ROOT`; only the explicit
`F44_PINNED_SCRIPT_MANAGER` or a sibling `frappe` checkout satisfies it.

Skipped tests (all 5 in the 226/5 run):
1. `the qualified vendor dispatcher is exercised when the explicit path is unset (standard bench discovery retained)`
2. `an explicit pinned dispatcher path is authoritative: a missing path fails closed even when a valid sibling vendor exists`
3. `a valid explicit pinned dispatcher path is digest-verified and drives the real dispatcher`
4. `the explicit path is executed instead of a sibling vendor checkout`
5. `a tampered explicit pinned dispatcher path is rejected even when a valid sibling vendor exists`

### 2. `test_timesheet_designation_client.js` — 1 root-only skip

Test: `an explicit pinned dispatcher path that is not readable fails closed`

Condition: skips with reason
`the unreadable-file case cannot be produced as root` when
`typeof process.getuid === "function" && process.getuid() === 0`.
It **runs** here (uid `1000`).

### 3. `test_boq_native_query_client.js` — 6 hermetic-child-only skips

These 6 tests are declared with `{ skip: HERMETIC_SKIP }`, where:

```js
const HERMETIC_CHILD_ENV = "F44_VENDOR_HERMETIC_CHILD";
const IS_HERMETIC_CHILD = process.env[HERMETIC_CHILD_ENV] === "1";
const HERMETIC_SKIP = IS_HERMETIC_CHILD ? "hermetic child process" : false;
```

They skip **only** inside a hermetic child process spawned by
`runHermeticChild()` with `F44_VENDOR_HERMETIC_CHILD=1`; that child runs with
`--test-name-pattern="the configured vendor root resolves every pinned vendor file"`,
so these controls are intentionally not re-entered. In the normal top-level
suite `IS_HERMETIC_CHILD` is `false`, so all 6 execute and pass. They are not
part of the earlier 5-skip split.

Tests:
1. `an unset vendor root uses the verified sibling discovery`
2. `an explicit missing vendor root fails the run although sibling data is valid`
3. `an explicit empty vendor root fails the run although sibling data is valid`
4. `an explicit vendor root that is a file fails the run`
5. `an explicit vendor root without the pinned apps fails the run`
6. `an explicit tampered vendor root fails the run although sibling data is valid`

## Conclusion for §8.1 / §8.2

The docs' universal claim `226 passed, 5 skipped` is environment-conditional,
not a property of the suite. The 5 skips are the timesheet dispatcher-probe
tests listed in §1, skipped when no sibling Frappe checkout (or explicit
`F44_PINNED_SCRIPT_MANAGER`) supplies the pinned `script_manager.js`.
In a bench/apps layout with sibling `frappe@314dec450f` present, the measured
result is **231 passed, 0 skipped, 0 failed** (also **35 passed** for the
separate `test_print_settings_properties.js` run with `NODE_PATH`).
