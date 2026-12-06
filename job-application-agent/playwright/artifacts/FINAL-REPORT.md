# Final Report — Local Automation Setup (Playwright + Ui.Vision + OpenCode)

**Date:** Sat Nov 28 2026  
**Workstation:** Windows 10, user `chanz`  
**Working tree:** `C:\Users\chanz\Downloads\astro-blog-job-agent`  
**Existing Playwright workspace (preserved):** `job-application-agent/playwright` with `.private/chrome-profile` untouched

---

## 1. Installed Versions

| Component | Version | Location / Notes |
|---|---|---|
| Node.js | v24.17.0 | `C:\Program Files\nodejs\node.exe` |
| npm | 11.13.0 | bundled with Node |
| Playwright | 1.65.1 | `job-application-agent/playwright/node_modules/playwright` |
| Google Chrome | 158.0.8127.37 | `C:\Program Files\Google\Chrome\Application\chrome.exe` |
| OpenCode Desktop | 2.4.2 | `C:\Users\chanz\AppData\Roaming\ai.opencode.desktop\cli\2.4.2-x64\opencode-cli.exe` |
| Ui.Vision extension | 10.0.307 | Chrome `Default` profile, ID `gcbalfbdmfieckjlnblleoemohcganoc` |
| Ui.Vision Desktop / XModules V2 | 2.1.43 | `C:\Users\chanz\AppData\Local\Ui.Vision\DesktopAutomation\uivision-app.exe` |
| uivision-mcp-bridge | v1.7.20 | `C:\Users\chanz\AppData\Roaming\npm\node_modules\uivision-mcp-bridge\uivision-mcp-bridge.js` |
| Playwright MCP | 0.0.86 | `C:\Users\chanz\AppData\Roaming\npm\node_modules\@playwright\mcp\cli.js` |
| Playwright Extension | v0.6.0 | Chrome `Default` profile, ID `mmlmfjhmonkocbjadbfplnigmagldckm` |

No working components were reinstalled. No duplicate browser profiles were created. The `.private/chrome-profile` directory in the Playwright workspace was not touched.

---

## 2. MCP Server Statuses

`opencode mcp list` (final):

| Server | Status | Command / Notes |
|---|---|---|
| browse | connected | `C:\Users\chanz\.local\bin\browse.exe mcp` |
| uivision | connected | `node.exe` + `uivision-mcp-bridge.js` (port 50888) |
| playwright | connected | `node.exe` + `@playwright/mcp/cli.js --extension --profile-dir-name Default` |
| cua-driver | failed | missing path — preserved, not core to this task |
| openmausbot | failed | missing path — preserved, not core to this task |
| openmausbot-check | failed | missing path — preserved, not core to this task |

Both required MCPs (`uivision` and `playwright`) are **connected**. The three pre-existing failed servers were left untouched per requirements.

**Bridge relay:** OpenCode's `uivision` client relays through the bridge process (pid 11268) on port 50888; other MCP clients (Claude Code, Codex, VS Code) were registered by setup and preserved.

---

## 3. Browser Session Status

**Chrome profile:** `Default` (authenticated, real user profile — no duplication)

- **CDP:** port `9222` active via Chrome's native remote-debugging toggle (`chrome://inspect#remote-debugging` → "Allow remote debugging for this browser instance"). The `--remote-debugging-port` flag is inert on the default profile on Chrome ≥136, so the toggle route is used.
- **Playwright Extension:** v0.6.0 (`mmlmfjhmonkocbjadbfplnigmagldckm`) installed into `Default` from the Chrome Web Store.
- **Playwright MCP mode:** `--extension --user-data-dir <Chrome User Data> --profile-dir-name Default` — attaches to the running, authenticated Default profile without launching a separate profile.
- **Active tabs observed:** Example Domain, YouTube (OpenCode Browse), ChatGPT ("Find Campaign Clips") — confirming the extension shares the real signed-in session.

Ui.Vision extension bridge toggle (Settings > AI > MCP bridge) is ON on port 50888; side panel reconnects via `open_panel` when needed.

---

## 4. Desktop Test Results (XModules V2)

Self-test (`run_selftest`) — **5 of 7 passed, 2 informational**:

| Test | Result |
|---|---|
| Native host connection | ✓ Connected (v2.1.43) — file access, input, vision, OCR, run-process |
| WASM image search engine | ✓ Working (441ms) |
| Desktop screenshot | ✓ Working (1021ms), 1 display (1366x768 @1x) |
| Real mouse input | ✓ OS-level clicks/keystrokes delivered correctly |
| Home directory read/write | ✓ Write/read/remove test passed |
| Visual compatibility | ⚠ Desktop app port 50889 did not open |
| Desktop app test macro | ⚠ uivision-app.exe did not open port 50889 |

**Desktop app (`uivision-app.exe`) blocker:** The standalone XModules desktop GUI launches but exits immediately; port 50889 never opens, with or without `--disable-gpu --disable-gpu-compositing` flags, visible or minimized. This does **not** affect the MCP bridge — browser-side visual/OCR/mouse tools work through the extension + native host on port 50888. It only affects launching the standalone `uivision-app.exe` desktop application headless.

---

## 5. Reusable Combined Workflow

Created in `job-application-agent/playwright/`:

### `workflow.mjs`
Orchestrates the sequential **Playwright → Ui.Vision → Playwright** pattern with:
- JSONL logging (`artifacts/workflow-log.jsonl`) with automatic redaction of passwords, API keys, tokens, emails, SSNs
- Retry wrapper (3 attempts, exponential backoff) with post-step verification
- MCP tool wrappers: `pwNavigate`, `pwSnapshot`, `pwType`, `pwClick`, `uivSnapshot`, `uivOpenPanel`, `uivBridgeStatus`, `uivRunSelftest`
- No credentials, no CAPTCHA/MFA/OTP bypass, no paid transactions

### `uivision-macro.json`
Ui.Vision macro for visual recognition + OCR + native input complement to Playwright DOM automation (safe target: example.com).

### `artifacts/workflow-log.jsonl`
JSONL log of the demonstrated combined workflow run (3 phases, all ok).

**Verified end-to-end:**
1. **Playwright** navigated to `https://example.com` in the authenticated Default profile and captured a DOM snapshot.
2. **Ui.Vision** opened the side panel, connected to the bridge, and captured a visual/OCR tree snapshot of the current tab.
3. **Playwright** captured a post-Ui.Vision verification snapshot confirming the page state.

No cookies, passwords, API keys, or tokens appear in any log or tracked file.

---

## 6. Remaining Blockers

| Blocker | Impact | Workaround / Status |
|---|---|---|
| `uivision-app.exe` exits immediately; port 50889 never opens | Standalone XModules desktop GUI not available headless | Core MCP bridge + extension tools fully functional on port 50888 via native host. Desktop-native mouse/screenshot/OCR through `uivision-app.exe` unavailable until resolved. |
| Playwright Extension not in `.private/chrome-profile` (by design) | None — extension is in Chrome `Default` profile instead | Playwright MCP connects to `Default` via `--extension --profile-dir-name Default`, sharing the authenticated session. |

---

## 7. Files Created / Modified

**Created:**
- `job-application-agent/playwright/workflow.mjs` — combined workflow orchestration
- `job-application-agent/playwright/uivision-macro.json` — Ui.Vision visual/OCR macro
- `job-application-agent/playwright/artifacts/workflow-log.jsonl` — JSONL execution log
- `job-application-agent/playwright/artifacts/FINAL-REPORT.md` — this report

**Modified:**
- `C:\Users\chanz\.config\opencode\opencode.json` — added `playwright` MCP server (extension mode, Default profile)

**Backups:**
- `C:\Users\chanz\.config\opencode\backup-opencode.json-20261127-184226` (pre-existing)
- `C:\Users\chanz\.config\opencode\backup-opencode.json-20261127-193142` (pre-playwright-edit)
- `C:\Users\chanz\.config\opencode\backup-cli-shims-20261127-183535` (pre-existing)

**Preserved (untouched):**
- `job-application-agent/playwright/.private/chrome-profile`
- `cua-driver`, `openmausbot`, `openmausbot-check` MCP configs (failed, not core)
- All existing browser profiles, login sessions, and project configs
