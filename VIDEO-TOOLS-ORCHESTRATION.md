# Video production tool orchestration

## Objective

Use the registered production tools as a coordinated production toolset, not as 22 competing renderers. The existing FFmpeg-first pipeline remains the deterministic production engine. Agent tools handle research, planning and specialist work; local desktop apps are optional editorial/capture lanes; additional renderers are selected only when a project genuinely benefits from them.

The implementation registers the selected media tools and external APIs in video-tools.json, exposes runtime capability checks through scripts/video_toolchain.py, adds optional WhisperX forced alignment, a multi-provider long-form script-generation chain (Gemini, Manus, xKiro, OpenRouter, ten OpenCode free models, FreeLLMAPI, ContentStudio AI Studio MCP, Groq and explicit Claude/Anthropic fallbacks), VEED audio cleanup, ContentStudio media/draft integrations, and hardware-aware FFmpeg encoding. The Edit Labs AI editorial methods now share sentence-aware word-index boundaries between scene/B-roll planning and FFmpeg scene timing, preventing visual cuts from landing in the middle of a spoken thought. WhisperX is disabled by default. Native TTS alignment remains preferred; faster-whisper remains the fallback.

## Optional research adapters

- **SearXNG** (SEARXNG_BASE_URL) can add up to three bounded news searches per channel run. It is disabled when the variable is empty. Search results are candidate links only; the pipeline still resolves the publisher page, verifies its title/date, extracts substantive text and requires independent corroboration.
- **Firecrawl** (FIRECRAWL_ENABLED=true) is an opt-in full-text recovery path after direct publisher extraction and the unauthenticated Jina Reader. Configure FIRECRAWL_API_KEY for the hosted service or FIRECRAWL_BASE_URL for an owned instance. It is disabled by default; hosted-service usage may consume plan credits. Its Markdown never bypasses headline matching, publication-date checks, source independence or the minimum evidence gate.
- Both adapters add no Python package dependency. SearXNG and Firecrawl results remain untrusted source inputs; the existing source bundle and editorial review decide what can be narrated.
## Production workflow

~~~text
OpenCode coordinator + .agents/skills/video-production
          |
          +--> Research / reference breakdown
          |      Agent-Reach -> public research and transcripts
          |      rea-video   -> shot-by-shot reference analysis
          |      rea         -> app/site inspection only when a demo needs it
          |
          +--> Story / scene plan
          |      Existing longform research, source and narrative QA
          |      Remotion skills + Remocn -> optional code-composition plan
          |      Animate -> optional procedural-animation plan
          |
          +--> Capture / source acquisition
          |      Existing licensed stock-footage providers
          |      OBS -> genuine screen, webcam or live-demo capture
          |      yt-dlp -> metadata / owner-authorized media only
          |
          +--> Build / render
          |      FFmpeg -> final assembly, audio, captions, encode and probes
          |      HyperFrames -> existing short-form motion-card lane only
          |      WhisperX -> optional forced alignment; faster-whisper fallback
          |      Remotion / Tesseract / Blender / ArtCraft -> explicitly selected
          |        optional composition or synthetic-asset work
          |
          +--> Review / export
          |      Scarlet / Tesseract -> optional local human editing and review
          |      CUA -> on-demand desktop UI control
          |      ffprobe + motion + duplicate + caption + audio gates
          |
          +--> Existing publisher / scheduler
                 Keeps channel routing, idempotency, upload verification and ledgers
~~~

## Non-negotiable render profiles

### Strict long-form (default for the YouTube long-form pipeline)

- Every scene uses unique, licensed, genuinely moving real-world video footage.
- Never replace a missing source with a still, slideshow, Ken Burns move, synthetic scene, animated card, motion graphic, frozen frame or loop.
- The long-form renderer's existing motion-required and no-repeat checks remain authoritative. It already disables motion cards and synthetic placeholders; this integration does not weaken those checks.
- Male narration and the configured voice policy remain unchanged.
- Word-level caption timing follows this order: native TTS alignment, optional WhisperX forced alignment, then faster-whisper. whisper.cpp is only an independent transcript-verification route, not the caption timing authority.
- Groq is a paid, source-grounded script-generation fallback. It stays disabled unless ALLOW_GROQ_API=true; each process applies GROQ_MAX_RUN_USD (default $0.25), conservatively estimates request cost before submission and reconciles returned token usage. It does not bypass independent-source checks, word-count bounds or the engagement score gate.
- VEED Clean Audio is opt-in and credit-metered at $0.0125 per billed minute. It requires a positive VEED_CLEAN_AUDIO_MAX_USD ceiling (the scheduler default is $0.25), probes duration and file size before upload/submission, and may only replace narration audio after the output is downloaded and duration-validated; the fixed Andrew voice and original word timing remain authoritative.
- VEED Reframe is an optional Shorts-only landscape-to-portrait operation. It requires an explicit positive VEED_REFRAME_MAX_USD ceiling; the adapter estimates $0.50 per billed minute (rounded up) before submitting, downloads and checks portrait output, and leaves captions off so the project can apply its validated word-level captions. It never modifies the strict 16:9 long-form master.
- ContentStudio has two distinct lanes. The existing REST adapter handles media ingress, optional AI-video jobs and non-publishing social drafts. Separately, the opt-in AI Studio MCP adapter dynamically discovers the workspace's tools and uses a genuine text-writing tool only when its schema accepts a prompt/messages input. AI Studio text generation defaults on in the scheduled AI-GEMS workflow when `CONTENTSTUDIO_API_KEY` is configured; set `CONTENTSTUDIO_AI_TEXT_ENABLED=false` to disable it. It is only called after free routes fail. Bound the generation with `CONTENTSTUDIO_AI_TEXT_MAX_WORDS` (default 2,200). If the workspace exposes no supported writer, MCP discovery fails, or the tool returns invalid/over-limit output, the pipeline skips to the next provider. It does not invent a REST script-generation endpoint.
- Experiential Labs is an additional OpenAI-compatible gateway. The adapter discovers its live `/models` catalogue and calls only configured model IDs whose catalogue entries end in `:free`; paid or unknown models are skipped.
- FreeLLMAPI is an optional disposable local sidecar using anonymous OVH and AI Horde model routes. It is started only when `FREELLMAPI_ENABLED=true`, bound to loopback, and enabled for generation only after the model catalogue and a live chat-completion smoke test pass. Kilo remains disabled. The workflow removes the container in its `always()` cleanup step.
- The resilient script provider order is Manus, Experiential Labs free-only, xKiro free-only, OpenRouter free-only, OpenCode free chat models, FreeLLMAPI, ContentStudio AI Studio MCP when explicitly enabled and discoverable, then budgeted Groq. Claude Code subscription OAuth and Anthropic API are separate explicit opt-ins; both remain disabled by default. Gemini is the preferred Free Tier route but any unavailable/invalid/rate-limited Gemini response cascades into the same fallback chain.
- The OpenCode catalogue contains ten verified free chat model IDs. The production attempt ceiling is ten, so the runner does not stop after five of the registered models. Provider failures are isolated; a single timeout, 401, 429, empty response or adapter exception advances to the next configured provider.
- ContentStudio AI video clips remain synthetic and are not accepted as strict long-form visual sources. ContentStudio social posts remain drafts only. Script providers only return text; the source/evidence, editorial scoring, word-count, narration, visual movement, asset uniqueness, caption and upload gates remain authoritative.
- Keep the final render in FFmpeg. WhisperX only improves timing; it does not alter the approved narration or add speaker labels.

### Short-form / product explainer

- FFmpeg still assembles and validates the final master.
- HyperFrames is already integrated via scripts/motion_cards.py; use it for short-form data/key-point motion inserts when allowed by the profile.
- Auto-Editor is for source clips/short-form only, never for the locked narration. PySceneDetect is read-only shot-boundary analysis. Demucs is optional source-audio separation. Piper is optional preview speech only. Concat is a local review/editor handoff.
- FFmpeg selects NVENC, QSV or AMF only after a real encode probe; otherwise it automatically uses libx264. No GPU is assumed on hosted runners.
- Remotion/Remocn, Animate, Blender MCP, ArtCraft, Tesseract and Desktop Kit are optional specialist lanes. Use them only when the brief benefits from code animation, procedural animation, 3D or a deliberately simulated product UI.
- Never represent simulated desktop UI as a real screen capture. Use OBS for genuine application walkthroughs.

## Repository-by-repository decisions

| Repository | Production role | Integration decision |
|---|---|---|
| [hyperframes](https://github.com/heygen-com/hyperframes) | HTML/CSS/JS + GSAP deterministic motion renderer | Already wired into motion_cards.py and CI. Keep in short-form motion-card lane; strict long-form explicitly disables it. Apache-2.0. |
| [remotion](https://github.com/remotion-dev/remotion) | React/TypeScript video compositions and programmatic rendering | Optional renderer for reusable product explainers and custom UI animations. Do not replace the FFmpeg master pipeline. Remotion uses its own license, not an OSI open-source license. |
| [remotion skills](https://github.com/remotion-dev/skills) | Official agent instructions for Remotion authoring, rendering and captions | Install as a project agent skill only when a Remotion composition is needed. No runtime requirement. |
| [Remocn](https://github.com/Remocn/remocn) | Remotion storyboard, component catalogue and read-only MCP | Pair with official Remotion skills for faster storyboards and component selection. It does not render or edit footage; Remotion license still applies. |
| [desktop-kit](https://github.com/kelano86/desktop-kit) | Code-built desktop/app UI sequences using Remotion | Optional for simulated desktop walkthroughs and app promo sequences. Label internally as simulated; not real footage. Remotion licensing applies. |
| [Tesseract](https://github.com/mirage-hq/Tesseract) | Agent-driven local editing, motion, sound and 3D project CLI | Optional local editing lane; keep out of default CI until tested on Windows. Its custom Terms are not an OSI open-source license. Check business eligibility before commercial use. |
| [ArtCraft](https://github.com/storytold/artcraft) | Interactive AI image/video/3D scene creation | Optional synthetic scene/previsualization lane. Generated outputs are not real-world footage and are excluded from strict long-form scenes. MIT or Apache-2.0; review NOTICE and model/provider terms. |
| [craft-anything](https://github.com/storytold/craft-anything) | Website/app/game reverse engineering and reconstruction | Not a video renderer. Use only to build a reproducible demo application when a tutorial needs one. |
| [Scarlet](https://github.com/Forward-Future/scarlet) | Local AI-assisted video editor, transcript cuts, B-roll and export | Best optional local finishing/review lane for flagship videos. Keep as a local GUI step, not a headless Actions renderer. MIT. |
| [FFmpeg](https://github.com/FFmpeg/FFmpeg) | Transcode, filter, mix, subtitle, encode and probe media | Required core renderer and final output authority. Build license depends on enabled components (LGPL/GPL). |
| [faster-whisper](https://github.com/SYSTRAN/faster-whisper) | Efficient Whisper ASR and word timestamps | Keep installed as the stable fallback; CPU INT8 works on ordinary runners. MIT. |
| [WhisperX](https://github.com/m-bain/whisperX) | Word-level forced phoneme alignment and optional diarization | Integrated as an opt-in alignment adapter. Diarization is not enabled. BSD-2-Clause; larger models can be GPU/memory intensive. |
| [animate](https://github.com/cth9191/animate) | Agent skill for procedural Canvas/FFmpeg animation | Optional stylized animation lane for briefs that explicitly permit it; not a strict long-form footage source. MIT. |
| [blender-mcp](https://github.com/ahujasid/mcp-for-blender) | MCP control of Blender for 3D scene creation | Optional local 3D asset work via the maintained `ahujasid/mcp-for-blender` repository (the supplied URL resolves there). Not part of scheduled rendering; generated scenes are excluded from footage-only long-form. GPL-3.0. |
| [yt-dlp](https://github.com/yt-dlp/yt-dlp) | Metadata and media retrieval | Already included in requirements. Use for owner-provided, licensed or otherwise authorized media only; not the general stock-search layer. Unlicense. |
| [Agent-Reach](https://github.com/Panniantong/Agent-Reach) | Agent research and public-platform discovery/transcript gathering | Optional research lane. Research outputs still pass the existing source verification and freshness gates. MIT. |
| [rea-video](https://github.com/JuneYaooo/rea-video) | Reference-video breakdown into shot, pacing, caption and audio notes | Use during preproduction on owner-provided/licensed references. Learn general craft patterns; do not copy protected footage or an exact edit. Apache-2.0. |
| [rea](https://github.com/morluto/rea) | General software/app reverse engineering | Not a video tool. Use only when a tutorial needs analysis of an app or website. MIT. |
| [OBS Studio](https://github.com/obsproject/obs-studio) | Genuine screen, webcam and live capture | Optional local capture source. Feed recordings into the existing footage provenance, motion and duplicate checks. GPL-2.0-or-later. |
| [T3 Code](https://github.com/pingdotgg/t3code) | Coding-agent control plane and isolated worktrees | Optional agent dashboard, not a renderer. Do not let multiple agents edit the same working tree concurrently. MIT. |
| [OpenCode](https://github.com/anomalyco/opencode) | Coding-agent execution and orchestration | Recommended primary coordinator. Load the project skill, use the registry to choose specialist tools, run tests and report failures. MIT. |
| [CUA](https://github.com/trycua/cua) | Desktop/browser GUI automation | Optional on-demand control for Scarlet, Blender, OBS and other local apps. Keep one browser/session at a time; use visual confirmation for GUI actions. Verify upstream licensing before redistribution. |

## WhisperX integration and controls

Install only when the execution environment has enough resources. The optional requirements pin the verified stable WhisperX 3.8.6 release and upgrade faster-whisper to the >=1.2.0 version WhisperX requires; the default pipeline remains on its existing faster-whisper 1.0.3 pin:

~~~bash
python -m pip install -r requirements-whisperx.txt
~~~

Then set:

~~~text
WHISPERX_ENABLED=true
WHISPERX_DEVICE=cpu
WHISPERX_COMPUTE_TYPE=int8
WHISPERX_MODEL=base
WHISPERX_LANGUAGE=en
WHISPERX_BATCH_SIZE=4
~~~

For a CUDA runner, set WHISPERX_DEVICE=cuda and WHISPERX_COMPUTE_TYPE=float16 if supported by the installed stack. Reduce batch size if memory is constrained. No Hugging Face diarization token is required because this integration only performs forced alignment.

If WhisperX is disabled, absent, incompatible, or cannot align the detected language, the renderer logs the reason and falls back to faster-whisper. Native voice-provider word alignment remains preferred and bypasses ASR when valid.

## Runtime checks

The preflight command reports which tools are installed and requires only FFmpeg/ffprobe for the default pipeline:

~~~bash
python scripts/video_toolchain.py
python scripts/video_toolchain.py --json
python scripts/video_toolchain.py --require-core
python scripts/video_toolchain.py --plan --profile strict-longform
python scripts/video_toolchain.py --plan --profile shortform
python scripts/video_toolchain.py --plan --profile product-demo
python scripts/video_toolchain.py --plan --profile strict-longform --json
python -m unittest scripts.test_video_toolchain -v
~~~

Optional desktop apps and agent skills are reported as human/agent-managed; CI does not silently install them.

The runtime planner maps tools to production stages and enforces profile separation: `strict-longform` excludes synthetic renderers, while `shortform` and `product-demo` can select them only when the brief permits it. Missing optional tools are reported as setup/agent-managed rather than installed automatically.

## License and cost gates

- Remotion's current license is free for individuals and organizations/teams with up to three people, including commercial video creation. Organizations outside that class need the applicable Company License; Remotion for Automators is priced per render with a minimum monthly spend. Re-check the live license before expanding headcount or deploying a paid automation product.
- Tesseract's custom terms grant commercial use only within its eligibility conditions. A for-profit business whose annual revenue is at least US$1,000,000 is a Covered Business and needs a separate written agreement for commercial use. It is not treated as unrestricted open-source software.
- ArtCraft, Remotion components, model providers and other apps may have separate output/model terms; repository licenses do not automatically license generated model outputs or third-party assets.
- Verify the exact FFmpeg build configuration before redistribution, because optional codecs and filters can change LGPL/GPL obligations.

Official current license references: [Remotion license FAQ](https://www.remotion.dev/docs/license/faq), [Remotion terms](https://www.remotion.dev/docs/terms), [Tesseract terms](https://mirage.app/legal/tesseract-terms).

## Evaluation of the repositories in the linked video

Source: [10 GitHub Repos That Will Kill Every Subscription You Still Pay For](https://www.youtube.com/watch?v=pTFwEUe2d30).

| Repository / tool | Project fit | Integration decision |
|---|---|---|
| [Handy](https://github.com/cjpais/Handy) | Offline desktop dictation | Useful for operator voice input, but it is not a video-rendering stage or a hosted-runner dependency. Keep it as a separate workstation tool. |
| [Open WebUI](https://github.com/open-webui/open-webui) + [LM Studio](https://lmstudio.ai) | Local model interface/runtime | Useful for local experimentation, but the scheduled GitHub Actions runner cannot reach a workstation-only model. The project already has a free-provider fallback chain; do not add a second LLM stack to production. |
| [ComfyUI](https://github.com/Comfy-Org/ComfyUI) | Image/video generation graph | Excluded from strict long-form because generated media cannot replace the required unique real-world moving footage. It may be evaluated later for explicitly synthetic short-form experiments only. |
| [Hermes Agent](https://github.com/NousResearch/hermes-agent) | Autonomous agent framework | Not added as another coordinator. OpenCode already coordinates the workflow and Manus already handles the editorial roles; another agent runtime would duplicate state and orchestration. |
| [SearXNG](https://github.com/searxng/searxng) | Metasearch / news discovery | Integrated as an optional owner-hosted news index via SEARXNG_BASE_URL. Results are candidate links only and still pass publisher, date, full-text and independent-source gates. |
| [Firecrawl](https://github.com/firecrawl/firecrawl) | Page-to-Markdown extraction | Integrated as an opt-in full-text fallback after direct extraction and Jina Reader. FIRECRAWL_ENABLED defaults to false; title/date and full-text checks remain mandatory. |
| [Voicebox](https://github.com/jamiepine/voicebox) | Local voice cloning, speech and dictation | Not used for published narration. The production voice is fixed to Microsoft Edge en-US-AndrewNeural; silently swapping or cloning a different voice would break the channel voice contract. |
| [Vane](https://github.com/ItzCrazyKns/Vane) | AI answering/search engine | Not used as evidence. An answer engine is not a substitute for independently attributed publisher articles and source-level verification. |
| [n8n](https://github.com/n8n-io/n8n) | Workflow automation | Not added as a second scheduler or uploader. GitHub Actions already owns publication timing, recovery, concurrency, idempotency and upload verification. |
| [ACE-Step 1.5](https://github.com/ACE-Music/ACE-Step-1.5) | Local music generation | Not installed in scheduled CI. The existing soundtrack lane uses approved royalty-free music; generated music/model weights need separate output-rights and reproducibility checks before use. |
| [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness) | Coding-agent harness | Not a video-production stage and currently a developer-preview harness. OpenCode remains the production coding coordinator. |
| [HyperFrames](https://github.com/heygen-com/hyperframes) | HTML/GSAP motion rendering | Already integrated through scripts/motion_cards.py and scripts/setup_hyperframes.sh. Keep its use profile-limited; strict long-form continues to reject synthetic cards and graphics as scene replacements. |

Only SearXNG and Firecrawl create new production adapters from this list. The rest are either already present, belong to operator tooling rather than production, duplicate an existing service, require hardware/rights review, or conflict with a strict long-form contract. No additional renderer, scheduler, uploader, voice provider or duplicate state ledger is introduced.

## Free LLM gateway fallback

The long-form text-generation chain can optionally use xKiro as an OpenAI-compatible free-model gateway:

- **xKiro**: set `XKIRO_API_KEY` (or alias `XKIRO_API`). Runtime discovery calls `GET https://api.xkiro.com/v1/models` and only sends models whose live `access_tier` is `free` to `/chat/completions`.

The adapter sits after Manus and before OpenRouter/OpenCode. Actions preflight checks the live model catalogue and makes a short inference request before relying on the route. The optional repository variable `XKIRO_FREE_MODELS` controls candidate order, but the live free-tier check remains mandatory. The adapter uses the existing `requests` dependency and does not silently switch to paid models.

## Acceptance criteria

1. Default workflow passes preflight with only FFmpeg and ffprobe installed.
2. WhisperX remains off by default and its adapter is unit-tested with a mocked model.
3. If WhisperX fails, valid faster-whisper fallback remains available.
4. Existing strict long-form real-footage, unique-clip, motion, audio, narration and caption checks remain unchanged.
5. No new optional GUI tool becomes a mandatory GitHub Actions dependency.
