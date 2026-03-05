shinydex-agent/
  pyproject.toml
  README.md
  LICENSE

  src/
    shinydex_agent/
      __init__.py
      cli.py

      config/
        models.py              # Pydantic models
        load.py                # load YAML -> models
        defaults.py            # default values

      core/
        orchestrator.py        # run lifecycle: start/stop/status
        run_context.py         # run_id, paths, timestamps, env snapshot
        artifacts.py           # screenshots, clips, file naming
        reporting.py           # summary.json + report.md
        timeline.py            # state transitions

      emulator/
        base.py                # EmulatorAdapter interface
        mgba_http.py           # mGBA-http adapter (requests/httpx)
        errors.py

      methods/
        base.py                # MethodRunner interface
        soft_reset_starter.py  # MVP-1 method runner
        random_encounter.py    # later

      detectors/
        base.py
        shiny_memory.py        # later (truth)
        ui_vision.py           # optional fallback (OpenCV templates)
        stuck.py               # detects “no progress”

      storage/
        db.py                  # sqlite schema + helpers
        models.py              # run records / metrics

      utils/
        hashing.py             # ROM hash, config hash
        time.py
        retry.py

  scripts/
    mgba/
      mGBASocketServer.lua     # from mGBA-http (vendor this)
      shiny_probe.lua          # optional: your helper lua routines

  presets/
    gen3/
      firered_soft_reset.yaml  # known-good config example
      emerald_starter.yaml

  templates/
    vision/
      battle_ui.png            # optional image templates
      menu_indicator.png

  docs/
    design.md
    stack.md
    getting-started.md
    troubleshooting.md

  tests/
    test_config.py
    test_paths.py
    test_reporting.py

  runs/                        # GENERATED, gitignored
    <run_id>/
      config_snapshot.yaml
      env.json
      timeline.json
      emulator.log
      summary.json
      report.md
      frames/
      clips/
      memory/

  .gitignore