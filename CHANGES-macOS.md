# macOS 版改了什么 / What this macOS build changes

Based on [CangjieVoice](https://github.com/Xiranwuxianxi/CangjieVoice) (Apache-2.0, see `LICENSE`). This is a modified version, not an official release by the original author.
本版在原项目上修改而来，不是原作者发布的。

**New files / 新增**：`attention.py`、`attention_data/`、`first_run.py`、`macsys.py`、`where.py`、`desktop/backends/macnative.py`、`app/src-tauri/src/mac.rs`、`app/src-tauri/tauri.macos.conf.json`、`app/ui/welcome.html`、`tests/test_mac_and_attention.py`、`packaging/macos/`、`updates.py`、`app/ui/update.html`、`tests/test_updates.py`、`.github/workflows/release.yml`、`desktop/guard.py`、`desktop/watch.py`、`bench/`、`tests/test_live.py`、`docs/COMPARE.md`、`docs/COMPARE.zh-CN.md`、`heard.py`、`tests/test_heard.py`、`assets/jieba.dict.utf8`（中文词频表 / Chinese word-frequency list，[cppjieba](https://github.com/yanyiwu/cppjieba) / [jieba](https://github.com/fxsjy/jieba)，MIT，见 / see `assets/jieba.LICENSE.txt`）、`assets/lexicon-us-en.txt`（英文读音表，来自 sherpa-onnx 的 kokoro-multi-lang-v1_1 模型包，数据出自 [misaki](https://github.com/hexgrad/misaki)，Apache-2.0 / English pronunciation list from the sherpa-onnx kokoro package, data by misaki, Apache-2.0）

**Modified files / 改过**：
- `.gitignore`
- `README.zh-CN.md`
- `app/src-tauri/Cargo.lock`
- `app/src-tauri/Cargo.toml`
- `app/src-tauri/src/main.rs`
- `app/src-tauri/tauri.conf.json`
- `app/ui/index.html`
- `app/ui/settings.html`
- `asr_homophone.py`
- `asr_names.py`
- `asr_sound.py`
- `assets/lexicon-names.txt`
- `av.py`
- `desktop/aim.py`
- `desktop/backends/base.py`
- `desktop/backends/macos.py`
- `desktop/chat.py`
- `desktop/cursor.py`
- `desktop/deepseek.py`
- `desktop/dsl.py`
- `desktop/everyday.py`
- `desktop/instant.py`
- `desktop/media.py`
- `desktop/ocr.py`
- `desktop/page.py`
- `desktop/phonetic.py`
- `desktop/runner.py`
- `desktop/spot.py`
- `docs/ADVANCED.zh-CN.md`
- `docs/ARCHITECTURE.zh-CN.md`
- `docs/EVERYDAY.zh-CN.md`
- `engine.py`
- `fast_chat.py`
- `history.py`
- `pc.py`
- `power.py`
- `requirements.txt`
- `server.py`
- `settings_store.py`
- `talk.py`
- `tests/test_agent_native_no_key.py`
- `tests/test_asr_accuracy.py`
- `tests/test_background_assistant.py`
- `tests/test_barge_in.py`
- `tests/test_cross_platform.py`
- `tests/test_desktop.py`
- `tests/test_direct_fast_mode.py`
- `tests/test_everyday.py`
- `tests/test_finder.py`
- `tests/test_floating_ui.py`
- `tests/test_head_start.py`
- `tests/test_office.py`
- `tests/test_phase_b.py`
- `tests/test_speed_and_precision.py`
- `tests/test_spot.py`
- `tests/test_understanding.py`
- `tests/test_wave2.py`
- `tests/test_wave3.py`
- `tests/test_wave4_forms.py`
- `desktop/backends/windows.py`
- `desktop/prefs.py`
- `desktop/providers.py`
- `tests/test_converse.py`
- `tests/test_settings_and_smart_ack.py`
- `tests/test_volume.py`

The English pages `README.md`, `docs/ADVANCED.md`, `docs/ARCHITECTURE.md` and `docs/EVERYDAY.md` are translations; the Chinese originals moved to `*.zh-CN.md`.
